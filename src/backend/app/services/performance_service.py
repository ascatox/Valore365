from __future__ import annotations

import logging
import statistics
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from math import exp, expm1, isfinite, log1p, sqrt

from ..models import (
    DrawdownPoint,
    DrawdownResponse,
    GainTimeseriesPoint,
    HallOfFameResponse,
    MonthlyReturnCell,
    MonthlyReturnsResponse,
    MWRResult,
    MWRTimeseriesPoint,
    PerformanceSummary,
    RankedPeriod,
    RollingWindowPoint,
    RollingWindowsResponse,
    TWRResult,
    TWRTimeseriesPoint,
    YearlyPerformanceResponse,
    YearlyPerformanceRow,
    YearlyReturnItem,
)
from ..config import get_settings
from ..repository import PortfolioRepository
from ..repository._cash_model import cash_delta_from_signed, settle_day
from ..repository._scope import EMPTY_SCOPE_MESSAGE, aggregate_identity, normalize_portfolio_ids

try:
    from scipy.optimize import brentq as scipy_brentq  # type: ignore
    from scipy.optimize import newton as scipy_newton  # type: ignore
except Exception:  # pragma: no cover - optional dependency in runtime
    scipy_brentq = None
    scipy_newton = None

logger = logging.getLogger(__name__)

# A portfolio id, or several ids read as one aggregate (vista aggregata).
PortfolioRef = int | Sequence[int]

# Side of the external flow that funds what the cash on hand did not cover.
IMPLICIT_CONTRIBUTION = 'implicit_contribution'


@dataclass(frozen=True)
class _ExternalFlow:
    """An external flow with no transaction row behind it (same shape as CashFlowEntry)."""

    date: str
    side: str
    amount: float


# Continuous-rate fallback of the IRR search (_solve_irr_continuous): the
# log growth over the flows' span (capped at one year) is searched in
# [-_IRR_LOG_GROWTH_LIMIT, +_IRR_LOG_GROWTH_LIMIT], so delta = ln(1 + r) covers
# [-25, 25] on windows of a year or more and any realistic period return on
# shorter ones (a +5% week is delta ~ 2.5, r ~ 1170% a year).
_IRR_LOG_GROWTH_LIMIT = 25.0
# |delta| * span_years above this would overflow exp() in the conversions.
_IRR_MAX_LOG_GROWTH = 700.0


def _irr_log_growth_grid() -> tuple[float, ...]:
    """Non-negative grid of log growth values, dense near 0 (~430 points)."""
    grid: list[float] = []
    for lo, hi, step in ((0.0, 0.5, 0.005), (0.5, 3.0, 0.025), (3.0, _IRR_LOG_GROWTH_LIMIT, 0.1)):
        n = int(round((hi - lo) / step))
        grid.extend(lo + step * i for i in range(n))
    grid.append(_IRR_LOG_GROWTH_LIMIT)
    return tuple(grid)


_IRR_LOG_GROWTH_GRID = _irr_log_growth_grid()


_PERIOD_TO_DAYS: dict[str, int] = {
    '1m': 30,
    '3m': 90,
    '6m': 180,
    '1y': 365,
    '3y': 1095,
}


@dataclass
class _LookupCache:
    """Memo for repository reads that repeat across one portfolio's analytics.

    Several endpoints back the performance screen and each resolves the same
    window, so without sharing they each re-read the inception date, the same
    cashflows, and the same daily valuation series — the last of which re-reads
    the entire price and FX history every time.

    Entries are per (user, scope) and expire, so a portfolio is never
    reported from prices older than the TTL. `lock` is held while filling the
    cache so a burst of simultaneous requests computes once instead of all at
    once; it is reentrant because the fill helpers call each other.
    """

    inception: date | None = None
    # list[CashFlowEntry] for one portfolio; dict[portfolio_id, list] for an
    # aggregate, so the cash model is folded per portfolio. Keyed by
    # (start, end, include_trades); start None = from the first transaction.
    cashflows: dict[tuple[date | None, date, bool], list | dict] = field(default_factory=dict)
    values: dict[date, float] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock)
    created_at: float = field(default_factory=time.monotonic)

    def expired(self, ttl: float, now: float) -> bool:
        return now - self.created_at >= ttl


class _LookupCacheStore:
    """Bounded, expiring store of per-(user, scope) lookup caches.

    The scope is the sorted tuple of portfolio ids, so a single portfolio is
    keyed by (id,) and an aggregate by every id it covers, in any order.
    """

    def __init__(self, ttl_seconds: float, max_entries: int) -> None:
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self._entries: dict[tuple[str, tuple[int, ...]], _LookupCache] = {}
        self._lock = threading.Lock()

    def get(self, user_id: str, portfolio_ids: int | tuple[int, ...]) -> _LookupCache:
        scope = (portfolio_ids,) if isinstance(portfolio_ids, int) else tuple(sorted(portfolio_ids))
        key = (user_id, scope)
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and not entry.expired(self.ttl, now):
                return entry

            # Drop whatever has aged out before growing, so a burst of distinct
            # portfolios cannot push the store past its bound.
            for stale_key in [k for k, v in self._entries.items() if v.expired(self.ttl, now)]:
                del self._entries[stale_key]
            while len(self._entries) >= self.max_entries:
                self._entries.pop(next(iter(self._entries)))

            entry = _LookupCache()
            self._entries[key] = entry
            return entry

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class PerformanceService:
    def __init__(
        self,
        repo: PortfolioRepository,
        *,
        cache_ttl_seconds: float | None = None,
        cache_max_entries: int = 512,
    ) -> None:
        self.repo = repo
        settings = get_settings()
        ttl = (
            cache_ttl_seconds
            if cache_ttl_seconds is not None
            else float(settings.performance_cache_ttl_seconds)
        )
        self._cache_store = _LookupCacheStore(ttl_seconds=ttl, max_entries=cache_max_entries)

    @staticmethod
    def _scope_key(portfolio_id: PortfolioRef) -> int | tuple[int, ...]:
        """An int for one portfolio, the sorted tuple of ids for an aggregate.

        A list holding a single id (after dropping duplicates and ids <= 0) is
        that portfolio, so it runs the exact single-portfolio path.
        """
        if isinstance(portfolio_id, int):
            return portfolio_id
        ids = normalize_portfolio_ids(portfolio_id)
        if not ids:
            raise ValueError(EMPTY_SCOPE_MESSAGE)
        if len(ids) == 1:
            return ids[0]
        return tuple(sorted(ids))

    @staticmethod
    def _response_identity(portfolio_id: PortfolioRef) -> dict:
        """portfolio_id / portfolio_ids reported in responses.

        One portfolio (an int) reports its id and portfolio_ids=None. A list of
        ids is an aggregate view: portfolio_id is 0 and portfolio_ids holds the
        normalized ids, also when the list names a single portfolio (the
        numbers are then exactly that portfolio's).
        """
        if isinstance(portfolio_id, int):
            return {"portfolio_id": portfolio_id, "portfolio_ids": None}
        ids = normalize_portfolio_ids(portfolio_id)
        if not ids:
            raise ValueError(EMPTY_SCOPE_MESSAGE)
        return aggregate_identity(ids)

    def _cache_for(self, portfolio_id: PortfolioRef, user_id: str) -> _LookupCache:
        scope = self._scope_key(portfolio_id)
        if isinstance(scope, tuple):
            # Ownership and a shared base currency are checked up front, so a
            # mixed-currency selection fails with a clear message instead of
            # summing values in different currencies.
            self.repo.resolve_portfolio_scope(list(scope), user_id)
        return self._cache_store.get(user_id, scope)

    def _inception_date(self, portfolio_id: PortfolioRef, user_id: str, cache: _LookupCache) -> date:
        scope = self._scope_key(portfolio_id)
        with cache.lock:
            if cache.inception is None:
                if isinstance(scope, tuple):
                    cache.inception = self.repo.get_portfolio_inception_date_multi(list(scope), user_id)
                else:
                    cache.inception = self.repo.get_portfolio_inception_date(scope, user_id)
            return cache.inception

    def _cashflows(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start: date | None,
        end: date,
        include_trades: bool,
        cache: _LookupCache,
    ) -> list | dict:
        """Cashflows of the window: a list, or {portfolio_id: list} for an aggregate."""
        scope = self._scope_key(portfolio_id)
        key = (start, end, include_trades)
        with cache.lock:
            if key not in cache.cashflows:
                if isinstance(scope, tuple):
                    cache.cashflows[key] = self.repo.get_external_cashflows_by_portfolio(
                        list(scope), user_id, start_date=start, end_date=end, include_trades=include_trades,
                    )
                else:
                    cache.cashflows[key] = self.repo.get_external_cashflows(
                        scope, user_id, start_date=start, end_date=end, include_trades=include_trades,
                    )
            return cache.cashflows[key]

    def _values(
        self, portfolio_id: PortfolioRef, user_id: str, dates, cache: _LookupCache
    ) -> dict[date, float]:
        scope = self._scope_key(portfolio_id)
        wanted = set(dates)
        # The lock spans the repository call, so simultaneous requests for the
        # same portfolio wait for the first to fill rather than each running the
        # full valuation themselves.
        with cache.lock:
            missing = wanted - cache.values.keys()
            if missing:
                if isinstance(scope, tuple):
                    cache.values.update(
                        self.repo.get_portfolio_values_in_range_multi(list(scope), user_id, missing)
                    )
                else:
                    cache.values.update(
                        self.repo.get_portfolio_values_in_range(scope, user_id, missing)
                    )
            return {d: cache.values[d] for d in wanted}

    @staticmethod
    def _days_between(start: date, end: date, step: int = 1) -> list[date]:
        days: list[date] = []
        cursor = start
        while cursor <= end:
            days.append(cursor)
            cursor += timedelta(days=step)
        return days

    # --- TWR return of one day / one subperiod ---
    #
    # r_t = (V_t - V_{t-1} - CF_t) / max(V_{t-1}, CF_t) for V_{t-1} > 0, with CF_t
    # the day's net external flow (+ = money in, end of day). When V_{t-1} >= CF_t
    # (every outflow, every day without flows, every ordinary deposit) this is the
    # plain (V_t - V_{t-1} - CF_t) / V_{t-1}. The floor only matters when a large
    # inflow lands on a tiny residual balance (a few euros left after a
    # withdrawal): the intraday gain of the new money is then measured on the
    # money itself, not on the residual (15 EUR / 0.56 EUR would read +2700%).
    # A value that drops to 0 gives a factor 0 on that day and r = 0 on every
    # later day while V_{t-1} <= 0: over a window that includes a total loss the
    # chained TWR stays -100%, even after new deposits.

    @staticmethod
    def _daily_twr_return(prev_value: float, curr_value: float, cf_amount: float) -> float:
        """Daily TWR return, 0 when there is no value to start from (V_{t-1} <= 0)."""
        if prev_value <= 0:
            return 0.0
        return (curr_value - prev_value - cf_amount) / max(prev_value, cf_amount)

    @staticmethod
    def _twr_flow_day_growth(
        start_value: float, value_before: float | None, end_value: float, cf_amount: float
    ) -> float:
        """Growth factor of a TWR subperiod ending on a (flow) day d.

        start_value is V_e of the previous event day (> 0), value_before V_{d-1}
        and end_value V_d, which includes the flow cf_amount. Equal to the
        product of the daily returns from e+1 to d: (V_{d-1} / V_e) * (1 + r_d).
        With V_{d-1} >= cf_amount this is exactly (V_d - cf_amount) / V_e; the
        day before only matters when the floor applies or when it is <= 0. A
        known V_{d-1} <= 0 means the value was wiped out inside the subperiod:
        the daily chain has a factor 0 on that day (and r = 0 on every day
        after it), so the growth is 0 whatever the flow of day d. Without
        V_{d-1} (not known) the subperiod keeps the plain formula.
        """
        if value_before is not None:
            if value_before <= 0.0:
                return 0.0
            if value_before < cf_amount:
                return (value_before / start_value) * ((end_value - value_before) / cf_amount)
        return 1.0 + (end_value - start_value - cf_amount) / start_value

    @staticmethod
    def _twr_valuation_days(start: date, end: date, flow_days) -> set[date]:
        """Every valuation calculate_twr reads: start, end, the flow days of the
        window and, for each flow day after start, the day before it."""
        days = {start, end}
        for d in flow_days:
            if start <= d <= end:
                days.add(d)
                if d > start:
                    days.add(d - timedelta(days=1))
        return days

    def _get_cashflows_with_fallback(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date,
        end_date: date,
        *,
        cache: _LookupCache | None = None,
    ) -> tuple[list, bool]:
        """Return (external_flows, implicit_only) for [start_date, end_date].

        External flows follow the cash model of the valuation
        (repository/_cash_model.py, TASK-46): explicit deposits/withdrawals,
        plus an ``implicit_contribution`` on every day whose buys, fees or
        withdrawals exceed the cash available (cash floors at 0, the
        shortfall came from outside). Buys paid from cash and sells (whose
        proceeds stay in cash) move value between cash and securities and are
        never flows; dividends, interest and fees are part of the return.

        The cash at the window start depends on the whole history, so the
        model is folded over every transaction up to ``end_date`` (one cached
        read). A portfolio with no deposits gets every buy as an implicit
        contribution: the old buy/sell fallback is a special case.

        ``implicit_only`` is True when the window has implicit contributions
        and no explicit deposit/withdrawal (formerly "trade fallback").
        """
        cache = cache if cache is not None else self._cache_for(portfolio_id, user_id)
        scope = self._scope_key(portfolio_id)
        history = self._cashflows(portfolio_id, user_id, None, end_date, True, cache)
        if isinstance(scope, tuple):
            return self._aggregate_cashflows_with_fallback(
                portfolio_id, user_id, start_date, end_date, scope, history, cache
            )
        flows = self._external_flows_from_history(history, start_date, end_date)
        return flows, self._implicit_only(flows)

    @staticmethod
    def _implicit_only(flows: list) -> bool:
        return bool(flows) and all(cf.side == IMPLICIT_CONTRIBUTION for cf in flows)

    @staticmethod
    def _external_flows_from_history(history: list, start_date: date, end_date: date) -> list:
        """Fold the cash model over one portfolio's cashflow history (O(n)).

        ``history`` holds every cash-moving transaction up to ``end_date``
        (buy/sell included). Days are settled exactly like the valuation fold:
        all of a day's movements first, then a negative balance becomes an
        implicit contribution and cash restarts from 0.
        """
        start_iso, end_iso = start_date.isoformat(), end_date.isoformat()
        out: list = []
        cash = 0.0
        open_day: str | None = None

        def close_day(day: str) -> None:
            nonlocal cash
            cash, implicit = settle_day(cash)
            if implicit > 0 and start_iso <= day <= end_iso:
                out.append(_ExternalFlow(date=day, side=IMPLICIT_CONTRIBUTION, amount=round(implicit, 8)))

        # Stable sort: the repository already returns (trade_at, id) order.
        for cf in sorted(history, key=lambda cf: cf.date):
            if open_day is not None and cf.date != open_day:
                close_day(open_day)
            open_day = cf.date
            cash += cash_delta_from_signed(cf.side, cf.amount)
            if cf.side in ("deposit", "withdrawal") and start_iso <= cf.date <= end_iso:
                out.append(cf)
        if open_day is not None:
            close_day(open_day)
        return out

    def _aggregate_cashflows_with_fallback(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date,
        end_date: date,
        scope: tuple[int, ...],
        history_by_portfolio: dict,
        cache: _LookupCache,
    ) -> tuple[list, bool]:
        """Combined external flows of an aggregate, cash model applied per portfolio.

        Each portfolio keeps its own cash (the aggregate value is the sum of
        the single-portfolio folds), so a portfolio funded by deposits and one
        tracked only by trades each get the flows they would have on their
        own. A transfer between two selected portfolios is a withdrawal in one
        and a deposit in the other: both enter the list and cancel out once
        flows are summed per day.
        """
        combined: list = []
        for pid in scope:
            combined.extend(
                self._external_flows_from_history(history_by_portfolio.get(pid, []), start_date, end_date)
            )
        combined.sort(key=lambda cf: cf.date)
        return combined, self._implicit_only(combined)

    def calculate_twr(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        *,
        cache: _LookupCache | None = None,
    ) -> TWRResult:
        cache = cache if cache is not None else self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        period_days = max((end - start).days, 1)

        cashflows, _ = self._get_cashflows_with_fallback(portfolio_id, user_id, start, end, cache=cache)
        # Same cash model as the valuation: deposits/withdrawals and the
        # implicit contributions that fund buys beyond the available cash.
        cashflow_by_day: dict[date, float] = {}
        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            cashflow_by_day[day] = cashflow_by_day.get(day, 0.0) + float(cf.amount)

        # One valuation query for every day this calculation can touch: the start,
        # the end, every cashflow day in between (the subperiod loop below and
        # the start day it may move to) and the day before each of them (the
        # denominator floor and the wiped-out check of _twr_flow_day_growth).
        values = self._values(
            portfolio_id,
            user_id,
            self._twr_valuation_days(start, end, cashflow_by_day),
            cache,
        )

        start_value = values[start]

        if start_value <= 0:
            first_positive_cf_day = next(
                (d for d in sorted(cashflow_by_day.keys()) if start <= d <= end and cashflow_by_day.get(d, 0.0) > 0),
                None,
            )
            if first_positive_cf_day is not None:
                start = first_positive_cf_day
                period_days = max((end - start).days, 1)
                start_value = values[start]

        if start_value <= 0:
            # Nessun valore da cui partire (es. quotazioni assenti all'inizio
            # dello storico): il rendimento non e' calcolabile, non e' zero.
            return TWRResult(
                twr_pct=None,
                twr_annualized_pct=None,
                period_days=period_days,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
            )

        event_days = sorted(d for d in cashflow_by_day.keys() if start < d <= end)
        linked = 1.0
        subperiod_start_value = start_value

        # A flow dated `end` already makes `end` an event day: processing it a
        # second time would subtract that flow again (AUDIT-F1).
        subperiod_ends = event_days if event_days and event_days[-1] == end else event_days + [end]
        for day in subperiod_ends:
            end_value = values[day]
            cf_amount = cashflow_by_day.get(day, 0.0) if day in event_days else 0.0
            if subperiod_start_value > 0:
                linked *= self._twr_flow_day_growth(
                    subperiod_start_value, values.get(day - timedelta(days=1)), end_value, cf_amount
                )
            subperiod_start_value = end_value

        twr = linked - 1.0
        twr_ann: float | None = None
        if period_days >= 365 and (1.0 + twr) > 0:
            twr_ann = ((1.0 + twr) ** (365.0 / period_days) - 1.0) * 100.0

        return TWRResult(
            twr_pct=round(twr * 100.0, 4),
            twr_annualized_pct=round(twr_ann, 4) if twr_ann is not None else None,
            period_days=period_days,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )

    def calculate_mwr(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        *,
        cache: _LookupCache | None = None,
    ) -> MWRResult:
        cache = cache if cache is not None else self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        period_days = max((end - start).days, 1)

        cashflows, _ = self._get_cashflows_with_fallback(portfolio_id, user_id, start, end, cache=cache)
        cashflow_by_day: dict[date, float] = {}
        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            cashflow_by_day[day] = cashflow_by_day.get(day, 0.0) + float(cf.amount)
        # Same valuation days as calculate_twr (start, end and the flow days in
        # between), so the start may move to a flow day without a new query.
        values = self._values(
            portfolio_id,
            user_id,
            {start, end} | {d for d in cashflow_by_day if start <= d <= end},
            cache,
        )
        start_value = values[start]
        end_value = values[end]

        if start_value == 0 and not cashflows and end_value == 0:
            # Niente capitale ne' movimenti nella finestra: non c'e' nulla da
            # misurare, come per il TWR il rendimento e' null (non 0) e il tool
            # lo spiega con mwr_null_reason 'non_calcolabile' (TASK-92).
            # converged resta True: nessun solutore e' fallito.
            return MWRResult(
                mwr_pct=None,
                period_days=period_days,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                converged=True,
            )

        # Same window rule as calculate_twr (AUDIT-F2): with nothing invested at
        # the start, the period begins on the first day with a positive net
        # flow, so period_days and mwr_pct cover only the invested days.
        if start_value <= 0:
            first_positive_cf_day = next(
                (d for d in sorted(cashflow_by_day) if start <= d <= end and cashflow_by_day[d] > 0),
                None,
            )
            if first_positive_cf_day is not None:
                start = first_positive_cf_day
                period_days = max((end - start).days, 1)
                start_value = values[start]

        flows: list[tuple[float, float]] = []
        # Investor perspective: initial portfolio value is an outflow.
        if start_value != 0:
            flows.append((0.0, -float(start_value)))

        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            # Flows dated on/before start are already inside start_value
            # (portfolio value includes transactions with trade date <= start).
            if day <= start:
                continue
            days = float((day - start).days)
            # Repo amount sign is portfolio perspective; invert for investor perspective.
            flows.append((days, -float(cf.amount)))

        flows.append((float((end - start).days), float(end_value)))

        if not flows:
            return MWRResult(
                mwr_pct=None,
                period_days=period_days,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                converged=True,
            )

        has_pos = any(cf > 0 for _, cf in flows)
        has_neg = any(cf < 0 for _, cf in flows)
        if not (has_pos and has_neg):
            return MWRResult(
                mwr_pct=None,
                period_days=period_days,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                converged=False,
            )

        irr = self._solve_irr_detailed(flows)
        if irr is None:
            return MWRResult(
                mwr_pct=None,
                period_days=period_days,
                start_date=start.isoformat(),
                end_date=end.isoformat(),
                converged=False,
            )
        rate, log_rate = irr

        # Dense scan only here (not in the timeseries loops): the solver's
        # coarse probe misses close roots such as 10% / 20% (AUDIT-G1).
        root_count = self._irr_root_count(flows)
        multiple_roots = root_count > 1
        if multiple_roots:
            logger.warning(
                "MWR: NPV has %d roots in [-0.99, 10]; IRR is ambiguous, returning %.6f.",
                root_count, rate,
            )

        # Same convention as TWR: mwr_pct is the period return, the
        # annualized rate is exposed separately only for periods >= 1 year.
        mwr_ann: float | None = None
        if period_days >= 365 and isfinite(rate):
            mwr_ann = round(rate * 100.0, 4)

        return MWRResult(
            # From the log rate: exact also when the annual rate is extreme
            # (short windows, see _solve_irr_continuous).
            mwr_pct=self._log_rate_to_cumulative_pct(log_rate, period_days),
            mwr_annualized_pct=mwr_ann,
            period_days=period_days,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            converged=True,
            multiple_roots=multiple_roots,
        )

    def get_performance_summary(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        period: str = '1y',
    ) -> PerformanceSummary:
        # One cache for the whole summary: TWR, MWR and the totals below all
        # want the same inception date, the same cashflows and the same
        # end-of-period value, which used to be a dozen separate connections.
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_period_range(portfolio_id, user_id, period, cache=cache)

        cashflows, _ = self._get_cashflows_with_fallback(
            portfolio_id, user_id, start, end, cache=cache
        )
        # Un'unica lettura dei valori per tutto il riepilogo: TWR e MWR li
        # trovano gia' in cache (anche il giorno prima di ogni flusso, che il
        # TWR legge per il pavimento del denominatore). Il valore iniziale e'
        # quello di fine giornata precedente a `start`, perche' i flussi della
        # finestra includono il giorno `start` (get_external_cashflows e'
        # inclusivo).
        before_start = start - timedelta(days=1)
        flow_days = {date.fromisoformat(cf.date) for cf in cashflows}
        values = self._values(
            portfolio_id,
            user_id,
            {before_start} | flow_days | self._twr_valuation_days(start, end, flow_days),
            cache,
        )

        twr = self.calculate_twr(portfolio_id, user_id, start, end, cache=cache)
        mwr = self.calculate_mwr(portfolio_id, user_id, start, end, cache=cache)

        # Apporti impliciti (acquisti/uscite oltre la liquidita' disponibile)
        # contano come versamenti: senza, net_invested e absolute_gain non
        # tornerebbero con il valore, che li include.
        implicit_contributions = sum(cf.amount for cf in cashflows if cf.side == IMPLICIT_CONTRIBUTION)
        total_deposits = sum(cf.amount for cf in cashflows if cf.side == 'deposit') + implicit_contributions
        total_withdrawals = sum(-cf.amount for cf in cashflows if cf.side == 'withdrawal')
        net_invested = total_deposits - total_withdrawals
        current_value = values[end]

        # Prima del primo movimento il portafoglio vale 0. In una finestra che
        # parte dopo, un valore iniziale <= 0 indica quotazioni mancanti (o un
        # portafoglio azzerato): meglio N/D che quasi tutto il patrimonio
        # presentato come guadagno.
        initial_value: float | None = values[before_start]
        if initial_value <= 0 and start > self._inception_date(portfolio_id, user_id, cache):
            initial_value = None
        absolute_gain = (
            round(current_value - initial_value - net_invested, 2) if initial_value is not None else None
        )

        period_days = max((end - start).days, 1)
        return PerformanceSummary(
            period=period,
            period_label=self._period_label(period),
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            period_days=period_days,
            twr=twr,
            mwr=mwr,
            total_deposits=round(total_deposits, 2),
            total_withdrawals=round(total_withdrawals, 2),
            net_invested=round(net_invested, 2),
            initial_value=round(initial_value, 2) if initial_value is not None else None,
            current_value=round(current_value, 2),
            absolute_gain=absolute_gain,
            implicit_contributions=round(implicit_contributions, 2),
        )

    def get_twr_timeseries(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[TWRTimeseriesPoint]:
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        cashflows, _ = self._get_cashflows_with_fallback(portfolio_id, user_id, start, end, cache=cache)

        cf_by_day: dict[date, float] = {}
        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            cf_by_day[day] = cf_by_day.get(day, 0.0) + float(cf.amount)

        values = self._values(portfolio_id, user_id, self._days_between(start, end), cache)

        points: list[TWRTimeseriesPoint] = []
        cumulative = 1.0
        points.append(
            TWRTimeseriesPoint(
                date=start.isoformat(),
                cumulative_twr_pct=0.0,
                portfolio_value=round(values.get(start, 0.0), 2),
            )
        )

        cursor = start + timedelta(days=1)
        while cursor <= end:
            prev_day = cursor - timedelta(days=1)
            prev_value = float(values.get(prev_day, 0.0))
            curr_value = float(values.get(cursor, 0.0))
            cf_amount = float(cf_by_day.get(cursor, 0.0))

            cumulative *= 1.0 + self._daily_twr_return(prev_value, curr_value, cf_amount)

            points.append(
                TWRTimeseriesPoint(
                    date=cursor.isoformat(),
                    cumulative_twr_pct=round((cumulative - 1.0) * 100.0, 4),
                    portfolio_value=round(curr_value, 2),
                )
            )
            cursor += timedelta(days=1)

        return points

    def get_gain_timeseries(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[GainTimeseriesPoint]:
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        # Deposits/withdrawals plus implicit contributions (cash model)
        cashflows, _ = self._get_cashflows_with_fallback(portfolio_id, user_id, start, end, cache=cache)

        cf_by_day: dict[date, float] = {}
        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            cf_by_day[day] = cf_by_day.get(day, 0.0) + float(cf.amount)

        # Base di partenza: il valore di fine giornata precedente a `start`, come
        # initial_value di get_performance_summary (i flussi del giorno `start`
        # sono contati sotto). Senza, in ogni finestra che non parte
        # dall'inception l'intero patrimonio iniziale risultava guadagno. Un
        # valore <= 0 (quotazioni mancanti) vale 0. Dall'inception la base e' 0
        # per definizione (nessun movimento prima): niente lettura in piu',
        # cosi' la valutazione resta condivisa con le altre serie.
        before_start = start - timedelta(days=1)
        from_inception = start <= self._inception_date(portfolio_id, user_id, cache)
        values = self._values(
            portfolio_id,
            user_id,
            set(self._days_between(start, end)) | (set() if from_inception else {before_start}),
            cache,
        )
        baseline = 0.0 if from_inception else max(float(values[before_start]), 0.0)

        points: list[GainTimeseriesPoint] = []
        # net_invested_t = baseline + flussi netti da `start` (incluso) a t.
        cumulative_invested = baseline
        cursor = start
        while cursor <= end:
            cumulative_invested += cf_by_day.get(cursor, 0.0)
            pv = values[cursor]
            gain = pv - cumulative_invested
            points.append(
                GainTimeseriesPoint(
                    date=cursor.isoformat(),
                    portfolio_value=round(pv, 2),
                    net_invested=round(cumulative_invested, 2),
                    absolute_gain=round(gain, 2),
                )
            )
            cursor += timedelta(days=1)

        return points

    def get_mwr_timeseries(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[MWRTimeseriesPoint]:
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        period_days = (end - start).days

        # Weekly sampling for periods > 365 days to limit IRR solves
        if period_days > 365:
            step = 7
        else:
            step = 1

        # Pre-fetch all cashflows once (cash model, implicit contributions included)
        cashflows, _ = self._get_cashflows_with_fallback(portfolio_id, user_id, start, end, cache=cache)
        net_by_day: dict[date, float] = {}
        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            net_by_day[day] = net_by_day.get(day, 0.0) + float(cf.amount)
        first_positive_cf_day = next(
            (d for d in sorted(net_by_day) if start <= d <= end and net_by_day[d] > 0), None
        )
        # Same dates the cursor walk below visits, plus the tail point at 'end'
        # and the day the MWR window may move to (one query either way).
        values = self._values(
            portfolio_id,
            user_id,
            set(self._days_between(start, end, step))
            | {end}
            | ({first_positive_cf_day} if first_positive_cf_day is not None else set()),
            cache,
        )

        # Same window rule as calculate_mwr (AUDIT-F2): with nothing invested at
        # the start, the MWR starts on the first day with a positive net flow,
        # so each point compounds the rate over the invested days only and the
        # last point equals calculate_mwr(start, end).
        mwr_start = start
        start_value = values[start]
        if start_value <= 0 and first_positive_cf_day is not None:
            mwr_start = first_positive_cf_day
            start_value = values[mwr_start]

        # Pre-compute cashflow list with day offsets; flows dated on/before
        # the MWR start are already inside start_value.
        cf_entries: list[tuple[date, float, float]] = []  # (day, days_from_mwr_start, amount_investor)
        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            if day <= mwr_start:
                continue
            days_offset = float((day - mwr_start).days)
            cf_entries.append((day, days_offset, -float(cf.amount)))

        def point_pct(cursor: date) -> float | None:
            # Before (and on) the MWR start nothing is invested yet: 0, like the TWR series.
            if cursor <= mwr_start:
                return 0.0
            cursor_days = float((cursor - mwr_start).days)
            flows: list[tuple[float, float]] = []
            if start_value != 0:
                flows.append((0.0, -float(start_value)))
            for day, days_offset, inv_amount in cf_entries:
                if day <= cursor:
                    flows.append((days_offset, inv_amount))
            flows.append((cursor_days, float(values[cursor])))

            has_pos = any(cf > 0 for _, cf in flows)
            has_neg = any(cf < 0 for _, cf in flows)
            if not (has_pos and has_neg):
                return None
            irr = self._solve_irr_detailed(flows)
            if irr is None:
                return None
            # Cumulative period return, comparable with the TWR series
            return self._log_rate_to_cumulative_pct(irr[1], cursor_days)

        points: list[MWRTimeseriesPoint] = []
        points.append(MWRTimeseriesPoint(date=start.isoformat(), cumulative_mwr_pct=0.0))

        cursor = start + timedelta(days=step)
        while cursor <= end:
            points.append(MWRTimeseriesPoint(date=cursor.isoformat(), cumulative_mwr_pct=point_pct(cursor)))
            cursor += timedelta(days=step)

        # Ensure the last point is exactly 'end' if we didn't land on it
        if points[-1].date != end.isoformat():
            points.append(MWRTimeseriesPoint(date=end.isoformat(), cumulative_mwr_pct=point_pct(end)))

        return points

    # --- Advanced analytics ---

    _MONTH_NAMES = ['Gen', 'Feb', 'Mar', 'Apr', 'Mag', 'Giu',
                    'Lug', 'Ago', 'Set', 'Ott', 'Nov', 'Dic']

    def _build_monthly_returns(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
        *,
        cache: _LookupCache | None = None,
    ) -> tuple[list[dict], list[dict]]:
        """Single-pass computation of daily TWR series and monthly returns.

        Returns:
            (daily_series, monthly_returns) where:
            - daily_series: [{'date': date, 'cumulative_twr': float, 'portfolio_value': float}, ...]
            - monthly_returns: [{'year': int, 'month': int, 'return_pct': float}, ...]
        """
        cache = cache if cache is not None else self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        cashflows, _ = self._get_cashflows_with_fallback(portfolio_id, user_id, start, end, cache=cache)

        cf_by_day: dict[date, float] = {}
        for cf in cashflows:
            day = date.fromisoformat(cf.date)
            cf_by_day[day] = cf_by_day.get(day, 0.0) + float(cf.amount)

        values = self._values(portfolio_id, user_id, self._days_between(start, end), cache)

        daily_series: list[dict] = []
        cumulative = 1.0
        prev_value = values[start]
        daily_series.append({'date': start, 'cumulative_twr': cumulative, 'portfolio_value': prev_value})

        # Track month boundaries for monthly returns
        month_start_cum = cumulative
        current_month = (start.year, start.month)
        monthly_returns: list[dict] = []

        cursor = start + timedelta(days=1)
        while cursor <= end:
            curr_value = values[cursor]
            cf_amount = float(cf_by_day.get(cursor, 0.0))

            cumulative *= 1.0 + self._daily_twr_return(prev_value, curr_value, cf_amount)

            daily_series.append({'date': cursor, 'cumulative_twr': cumulative, 'portfolio_value': curr_value})

            # Check month boundary
            cursor_month = (cursor.year, cursor.month)
            if cursor_month != current_month:
                # Close previous month
                if month_start_cum > 0:
                    month_return = (daily_series[-2]['cumulative_twr'] / month_start_cum - 1.0) * 100.0
                else:
                    month_return = 0.0
                monthly_returns.append({
                    'year': current_month[0],
                    'month': current_month[1],
                    'return_pct': round(month_return, 4),
                })
                month_start_cum = daily_series[-2]['cumulative_twr']
                current_month = cursor_month

            prev_value = curr_value
            cursor += timedelta(days=1)

        # Close final (partial) month
        if month_start_cum > 0 and daily_series:
            month_return = (daily_series[-1]['cumulative_twr'] / month_start_cum - 1.0) * 100.0
        else:
            month_return = 0.0
        monthly_returns.append({
            'year': current_month[0],
            'month': current_month[1],
            'return_pct': round(month_return, 4),
        })

        return daily_series, monthly_returns

    @staticmethod
    def _yearly_twr_from_daily(daily_series: list[dict]) -> dict[int, float]:
        """Anno -> TWR di periodo (%), dal rapporto dei cumulati a fine anno.

        Stessa logica dei bucket mensili di _build_monthly_returns applicata ai
        confini d'anno: il prodotto dei rendimenti annui telescopizza esattamente
        nel TWR totale della finestra, senza l'arrotondamento intermedio dei
        mensili. Unica definizione usata da heatmap, hall of fame e tabella annuale.
        """
        if not daily_series:
            return {}

        yearly_returns: dict[int, float] = {}
        year_start_cum = daily_series[0]['cumulative_twr']
        current_year = daily_series[0]['date'].year

        for i in range(1, len(daily_series)):
            cursor_year = daily_series[i]['date'].year
            if cursor_year != current_year:
                if year_start_cum > 0:
                    year_return = (daily_series[i - 1]['cumulative_twr'] / year_start_cum - 1.0) * 100.0
                else:
                    year_return = 0.0
                yearly_returns[current_year] = round(year_return, 4)
                year_start_cum = daily_series[i - 1]['cumulative_twr']
                current_year = cursor_year

        # Close final (partial) year
        if year_start_cum > 0:
            year_return = (daily_series[-1]['cumulative_twr'] / year_start_cum - 1.0) * 100.0
        else:
            year_return = 0.0
        yearly_returns[current_year] = round(year_return, 4)

        return yearly_returns

    def get_monthly_returns(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> MonthlyReturnsResponse:
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        daily, monthly = self._build_monthly_returns(portfolio_id, user_id, start, end, cache=cache)

        twr_by_year = self._yearly_twr_from_daily(daily)
        yearly_returns = [
            YearlyReturnItem(year=y, return_pct=v) for y, v in sorted(twr_by_year.items())
        ]

        return MonthlyReturnsResponse(
            **self._response_identity(portfolio_id),
            cells=[MonthlyReturnCell(**m) for m in monthly],
            yearly_returns=yearly_returns,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )

    def get_yearly_returns(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        *,
        cache: _LookupCache | None = None,
    ) -> YearlyPerformanceResponse:
        """TWR e MWR per anno civile su tutta la storia del portafoglio.

        Indipendente dal selettore di periodo: nessun start_date/end_date. Ogni
        anno Y va dalla chiusura dell'anno precedente (o dall'inception per il
        primo anno) a min(31 dicembre Y, oggi) — vedi Step 1.1 del piano: con
        l'ancoraggio al 1 gennaio le righe non ricomporrebbero il TWR totale, i
        flussi del 1 gennaio sparirebbero dentro il valore iniziale e gli anni
        bisestili avrebbero un day-count diverso da quelli normali.

        Una sola passata giornaliera (_build_monthly_returns) alimenta tutti gli
        anni in memoria: nessuna valutazione né query di cashflow per anno. La
        convenzione dei cashflow (investor vs trade fallback) è decisa una sola
        volta su tutta la storia, cosi' non puo' cambiare da un anno all'altro.
        """
        cache = cache if cache is not None else self._cache_for(portfolio_id, user_id)
        inception = self._inception_date(portfolio_id, user_id, cache)
        today = date.today()

        if inception > today:
            # Una prima transazione datata nel futuro: la UI lo permette, e
            # _resolve_date_range solleverebbe ValueError('Intervallo date non
            # valido') per l'intera tabella. Nessun anno da mostrare, non un 400.
            return YearlyPerformanceResponse(
                **self._response_identity(portfolio_id),
                rows=[],
                start_date=today.isoformat(),
                end_date=today.isoformat(),
                cashflow_basis='investor',
            )

        flows, used_trade_fallback = self._get_cashflows_with_fallback(
            portfolio_id, user_id, inception, today, cache=cache
        )
        cashflow_basis = 'trades' if used_trade_fallback else 'investor'

        daily, _ = self._build_monthly_returns(portfolio_id, user_id, inception, today, cache=cache)
        twr_by_year = self._yearly_twr_from_daily(daily)
        value_by_day = {d['date']: d['portfolio_value'] for d in daily}

        flows_sorted = sorted(flows, key=lambda cf: cf.date)
        flow_idx = 0
        net_invested_at_year_start = 0.0
        # Giorni con flusso netto positivo, per la regola AUDIT-F2 dell'MWR.
        net_flow_by_day: dict[date, float] = {}
        for cf in flows:
            d = date.fromisoformat(cf.date)
            net_flow_by_day[d] = net_flow_by_day.get(d, 0.0) + float(cf.amount)
        positive_flow_days = sorted(d for d, amount in net_flow_by_day.items() if amount > 0)

        rows: list[YearlyPerformanceRow] = []

        for year in range(inception.year, today.year + 1):
            y_start = inception if year == inception.year else date(year - 1, 12, 31)
            y_end = min(date(year, 12, 31), today)
            period_days = max((y_end - y_start).days, 1)
            is_partial = (year == inception.year and inception > date(year, 1, 1)) or y_end < date(year, 12, 31)

            # Net invested cumulato fino all'inizio dell'anno (incluso), dai
            # flussi già in memoria — nessuna query aggiuntiva.
            while flow_idx < len(flows_sorted) and date.fromisoformat(flows_sorted[flow_idx].date) <= y_start:
                net_invested_at_year_start += float(flows_sorted[flow_idx].amount)
                flow_idx += 1

            year_values = [value_by_day[d] for d in value_by_day if y_start <= d <= y_end]
            unpriced = (
                (net_invested_at_year_start > 0 and value_by_day.get(y_start, 0.0) <= 0)
                or all(v <= 0 for v in year_values)
            )

            if unpriced:
                rows.append(YearlyPerformanceRow(
                    year=year,
                    twr_pct=None,
                    mwr_pct=None,
                    mwr_annualized_pct=None,
                    converged=False,
                    is_partial=is_partial,
                    has_prices=False,
                    start_date=y_start.isoformat(),
                    end_date=y_end.isoformat(),
                    period_days=period_days,
                ))
                continue

            twr_pct = twr_by_year.get(year)

            # MWR in linea, stessa costruzione di calculate_mwr ma sulla
            # finestra dell'anno; il taglio superiore (d <= y_end) e'
            # indispensabile perché calculate_mwr non ne ha uno (filtra solo
            # day <= start), quindi passargli i flussi non tagliati
            # includerebbe anche flussi futuri.
            # Stessa regola di finestra di calculate_mwr (AUDIT-F2): con valore
            # iniziale <= 0 l'MWR parte dal primo giorno con flusso netto
            # positivo, cosi' il rendimento di periodo copre solo i giorni
            # investiti (non capitalizza il tasso annuo sui giorni vuoti).
            mwr_start = y_start
            mwr_start_value = float(value_by_day[y_start])
            if mwr_start_value <= 0:
                first_positive = next((d for d in positive_flow_days if y_start <= d <= y_end), None)
                if first_positive is not None:
                    mwr_start = first_positive
                    mwr_start_value = float(value_by_day[mwr_start])
            mwr_days = max((y_end - mwr_start).days, 1)

            f: list[tuple[float, float]] = []
            if mwr_start_value != 0:
                f.append((0.0, -mwr_start_value))
            for cf in flows:
                d = date.fromisoformat(cf.date)
                if mwr_start < d <= y_end:
                    f.append((float((d - mwr_start).days), -float(cf.amount)))
            f.append((float((y_end - mwr_start).days), float(value_by_day[y_end])))

            has_pos = any(cf > 0 for _, cf in f)
            has_neg = any(cf < 0 for _, cf in f)

            mwr_pct: float | None = None
            mwr_annualized_pct: float | None = None
            converged = False
            if has_pos and has_neg:
                irr = self._solve_irr_detailed(f)
                if irr is not None:
                    rate, log_rate = irr
                    converged = True
                    mwr_pct = self._log_rate_to_cumulative_pct(log_rate, mwr_days)
                    if mwr_days >= 365 and isfinite(rate):
                        mwr_annualized_pct = round(rate * 100.0, 4)

            rows.append(YearlyPerformanceRow(
                year=year,
                twr_pct=twr_pct,
                mwr_pct=mwr_pct,
                mwr_annualized_pct=mwr_annualized_pct,
                converged=converged,
                is_partial=is_partial,
                has_prices=True,
                start_date=y_start.isoformat(),
                end_date=y_end.isoformat(),
                period_days=period_days,
            ))

        return YearlyPerformanceResponse(
            **self._response_identity(portfolio_id),
            rows=rows,
            start_date=inception.isoformat(),
            end_date=today.isoformat(),
            cashflow_basis=cashflow_basis,
        )

    def get_drawdown(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> DrawdownResponse:
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        daily, _ = self._build_monthly_returns(portfolio_id, user_id, start, end, cache=cache)

        peak = 0.0
        peak_date: date | None = None
        peak_value: float | None = None
        max_dd = 0.0
        max_dd_start: date | None = None
        max_dd_end: date | None = None
        current_dd_start: date | None = None
        points: list[DrawdownPoint] = []

        for d in daily:
            cum = d['cumulative_twr']
            if cum >= peak:
                peak = cum
                peak_date = d['date']
                peak_value = d['portfolio_value']
                current_dd_start = d['date']

            dd = ((cum - peak) / peak) * 100.0 if peak > 0 else 0.0

            if dd < max_dd:
                max_dd = dd
                max_dd_start = current_dd_start
                max_dd_end = d['date']

            points.append(DrawdownPoint(
                date=d['date'].isoformat(),
                drawdown_pct=round(dd, 4),
            ))

        current_dd = points[-1].drawdown_pct if points else 0.0

        return DrawdownResponse(
            **self._response_identity(portfolio_id),
            points=points,
            max_drawdown_pct=round(max_dd, 4),
            max_drawdown_start=max_dd_start.isoformat() if max_dd_start else None,
            max_drawdown_end=max_dd_end.isoformat() if max_dd_end else None,
            current_drawdown_pct=current_dd,
            peak_date=peak_date.isoformat() if peak_date else None,
            peak_value=round(peak_value, 2) if peak_value is not None else None,
        )

    def get_rolling_windows(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        window_months: int = 12,
        risk_free_rate: float = 2.0,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> RollingWindowsResponse:
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        _, monthly = self._build_monthly_returns(portfolio_id, user_id, start, end, cache=cache)

        points: list[RollingWindowPoint] = []

        for i in range(len(monthly)):
            if i < window_months - 1:
                continue
            window = monthly[i - window_months + 1: i + 1]

            # CAGR: chain monthly returns, annualize
            product = 1.0
            returns: list[float] = []
            for m in window:
                r = m['return_pct'] / 100.0
                product *= 1.0 + r
                returns.append(r)

            cagr = (product ** (12.0 / window_months) - 1.0) * 100.0 if product > 0 else None

            # Annualized volatility: stdev(monthly) * sqrt(12)
            vol: float | None = None
            if len(returns) > 1:
                try:
                    vol = statistics.stdev(returns) * sqrt(12) * 100.0
                except statistics.StatisticsError:
                    vol = None

            # Sharpe ratio
            sharpe: float | None = None
            if cagr is not None and vol is not None and vol > 0:
                sharpe = (cagr - risk_free_rate) / vol

            m_entry = monthly[i]
            label = f"{m_entry['year']}-{m_entry['month']:02d}"
            points.append(RollingWindowPoint(
                date=label,
                cagr_pct=round(cagr, 4) if cagr is not None else None,
                volatility_pct=round(vol, 4) if vol is not None else None,
                sharpe_ratio=round(sharpe, 4) if sharpe is not None else None,
            ))

        return RollingWindowsResponse(
            **self._response_identity(portfolio_id),
            window_months=window_months,
            risk_free_rate_pct=risk_free_rate,
            points=points,
        )

    def get_hall_of_fame(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        top_n: int = 5,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> HallOfFameResponse:
        cache = self._cache_for(portfolio_id, user_id)
        start, end = self._resolve_date_range(portfolio_id, user_id, start_date, end_date, cache=cache)
        daily, monthly = self._build_monthly_returns(portfolio_id, user_id, start, end, cache=cache)

        # Monthly ranking
        month_entries = [
            RankedPeriod(
                year=m['year'],
                month=m['month'],
                return_pct=m['return_pct'],
                label=f"{self._MONTH_NAMES[m['month'] - 1]} {m['year']}",
            )
            for m in monthly
        ]
        sorted_months = sorted(month_entries, key=lambda x: x.return_pct, reverse=True)
        best_months = sorted_months[:top_n]
        worst_months = list(reversed(sorted_months[-top_n:]))

        # Yearly ranking
        twr_by_year = self._yearly_twr_from_daily(daily)
        year_entries = [
            RankedPeriod(
                year=y,
                month=None,
                return_pct=v,
                label=str(y),
            )
            for y, v in twr_by_year.items()
        ]
        sorted_years = sorted(year_entries, key=lambda x: x.return_pct, reverse=True)
        best_years = sorted_years[:top_n]
        worst_years = list(reversed(sorted_years[-top_n:]))

        return HallOfFameResponse(
            **self._response_identity(portfolio_id),
            best_months=best_months,
            worst_months=worst_months,
            best_years=best_years,
            worst_years=worst_years,
        )

    def _resolve_date_range(
        self,
        portfolio_id: PortfolioRef,
        user_id: str,
        start_date: date | None,
        end_date: date | None,
        *,
        cache: _LookupCache | None = None,
    ) -> tuple[date, date]:
        cache = cache if cache is not None else self._cache_for(portfolio_id, user_id)
        portfolio_start = self._inception_date(portfolio_id, user_id, cache)
        end = end_date or date.today()
        start = start_date or portfolio_start

        if end < start:
            raise ValueError('Intervallo date non valido')

        if start < portfolio_start:
            start = portfolio_start

        return start, end

    def _resolve_period_range(
        self, portfolio_id: PortfolioRef, user_id: str, period: str, *, cache: _LookupCache | None = None,
    ) -> tuple[date, date]:
        cache = cache if cache is not None else self._cache_for(portfolio_id, user_id)
        period_key = (period or '').lower().strip()
        end = date.today()
        portfolio_start = self._inception_date(portfolio_id, user_id, cache)

        if period_key == 'ytd':
            start = date(end.year, 1, 1)
        elif period_key == 'all':
            start = portfolio_start
        elif period_key in _PERIOD_TO_DAYS:
            start = end - timedelta(days=_PERIOD_TO_DAYS[period_key])
        else:
            raise ValueError('period non valido')

        if start < portfolio_start:
            start = portfolio_start

        if end < start:
            start = end

        return start, end

    def _period_label(self, period: str) -> str:
        labels = {
            '1m': '1 mese',
            '3m': '3 mesi',
            '6m': '6 mesi',
            'ytd': 'Da inizio anno',
            '1y': '1 anno',
            '3y': '3 anni',
            'all': 'Da sempre',
        }
        return labels.get(period, period)

    @staticmethod
    def _annual_rate_to_cumulative_pct(rate: float, elapsed_days: float) -> float:
        """Convert an annualized IRR into the cumulative return (%) over the
        elapsed period, using the same ACT/365 day count as the solver.

        Computed as expm1(log1p(rate) * days / 365): exact also for the extreme
        annual rates of short windows (a +5% week is ~ +1170% a year, a -2% day
        ~ -99.94%), where (1 + rate) ** t loses the digits that matter.
        """
        if rate <= -1.0:
            return -100.0
        return PerformanceService._log_rate_to_cumulative_pct(log1p(rate), elapsed_days)

    @staticmethod
    def _log_rate_to_cumulative_pct(log_rate: float, elapsed_days: float) -> float:
        """Cumulative return (%) over elapsed_days of the continuously
        compounded annual rate log_rate = ln(1 + annual rate), ACT/365."""
        return round(expm1(log_rate * float(elapsed_days) / 365.0) * 100.0, 4)

    @staticmethod
    def _irr_root_count(flows: list[tuple[float, float]], low: float = -0.99, high: float = 10.0) -> int:
        """Number of real NPV roots in [low, high], scanned on a dense grid.

        ~400 points, densest in [-0.5, 1] where realistic rates live. A grid
        point with NPV exactly 0 counts once; the sign change around it is not
        counted again.
        """
        def npv(rate: float) -> float:
            return sum(cf / ((1.0 + rate) ** (days / 365.0)) for days, cf in flows)

        def segment(a: float, b: float, n: int) -> list[float]:
            return [a + (b - a) * i / n for i in range(n)]

        grid = segment(low, -0.5, 60) + segment(-0.5, 1.0, 240) + segment(1.0, high, 100) + [high]
        roots = 0
        last_sign = 0  # sign of the last non-zero finite NPV
        zero_since_last = False
        for x in grid:
            try:
                f = npv(x)
            except (OverflowError, ZeroDivisionError):
                continue
            if not isfinite(f):
                continue
            if f == 0.0:
                roots += 1
                zero_since_last = True
                continue
            sign = 1 if f > 0 else -1
            if last_sign and sign != last_sign and not zero_since_last:
                roots += 1
            last_sign = sign
            zero_since_last = False
        return roots

    def _solve_irr(self, flows: list[tuple[float, float]]) -> float | None:
        """Annual IRR (ACT/365) of investor-perspective (days, amount) flows.

        None when no root is found or the rate is not representable.
        """
        irr = self._solve_irr_detailed(flows)
        if irr is None or not isfinite(irr[0]):
            return None
        return irr[0]

    def _solve_irr_detailed(self, flows: list[tuple[float, float]]) -> tuple[float, float] | None:
        """(annual rate r, continuous rate ln(1 + r)) of the IRR, or None.

        The search in [-99%, +1000%] a year (_solve_irr_in_band) runs first and,
        when it finds a root, decides alone: results are unchanged wherever it
        worked. Only without a root there, the search continues in continuous
        rate space (_solve_irr_continuous): short windows have annualized rates
        far outside that band (+5% in a week is ~ +1170% a year, -2% in a day
        ~ -99.94%), which used to leave the MWR null. The continuous rate is
        what the period return is computed from, so it stays exact even where
        the annual rate is ~ -100% or overflows (r is then inf).
        """
        rate = self._solve_irr_in_band(flows)
        if rate is not None and isfinite(rate) and rate > -1.0:
            return rate, log1p(rate)
        log_rate = self._solve_irr_continuous(flows)
        if log_rate is None:
            return None
        try:
            rate = expm1(log_rate)
        except OverflowError:
            rate = float('inf')
        return rate, log_rate

    @staticmethod
    def _solve_irr_continuous(flows: list[tuple[float, float]]) -> float | None:
        """Root of NPV(delta) = sum(cf * exp(-delta * days / 365)) in delta = ln(1 + r).

        delta is searched as log growth over the flows' span (capped at one
        year), u = delta * min(span_years, 1), in [-25, 25]: delta in [-25, 25]
        for windows of a year or more, any period return between ~ -100% and
        e**25 on shorter ones. The grid walks outwards from delta = 0, so the
        bracket closest to 0 wins; non-finite NPV values are skipped. The
        bracket is bisected in delta.
        """
        span_years = max((days for days, _ in flows), default=0.0) / 365.0
        if span_years <= 0:
            return None
        scale = min(span_years, 1.0)

        def npv(delta: float) -> float:
            total = 0.0
            try:
                for days, cf in flows:
                    total += cf * exp(-delta * days / 365.0)
            except OverflowError:
                return float('nan')
            return total

        def bisect(lo: float, f_lo: float, hi: float) -> float | None:
            for _ in range(200):
                mid = (lo + hi) / 2.0
                f_mid = npv(mid)
                if not isfinite(f_mid):
                    return None
                if f_mid == 0.0 or abs(hi - lo) <= 1e-13 * max(1.0, abs(mid)):
                    return mid
                if (f_lo < 0.0) == (f_mid < 0.0):
                    lo, f_lo = mid, f_mid
                else:
                    hi = mid
            return (lo + hi) / 2.0

        f0 = npv(0.0)
        if not isfinite(f0):
            return None
        if f0 == 0.0:
            return 0.0

        def first_root() -> float | None:
            # Last finite point on each side: (delta, npv).
            last = {1.0: (0.0, f0), -1.0: (0.0, f0)}
            for u in _IRR_LOG_GROWTH_GRID[1:]:
                for side in (1.0, -1.0):
                    delta = side * u / scale
                    f = npv(delta)
                    if not isfinite(f):
                        continue
                    if f == 0.0:
                        return delta
                    prev_delta, prev_f = last[side]
                    if (prev_f < 0.0) != (f < 0.0):
                        return bisect(prev_delta, prev_f, delta)
                    last[side] = (delta, f)
            return None

        root = first_root()
        if root is None or not isfinite(root):
            return None
        # The period return exp(delta * span) - 1 must stay representable.
        if abs(root) * span_years > _IRR_MAX_LOG_GROWTH:
            return None
        return root

    def _solve_irr_in_band(self, flows: list[tuple[float, float]]) -> float | None:
        """IRR search on the annual rate in [-0.99, 10] (the original solver)."""
        def npv(rate: float) -> float:
            if rate <= -0.999999:
                return float('inf')
            total = 0.0
            for days, cf in flows:
                total += cf / ((1.0 + rate) ** (days / 365.0))
            return total

        def d_npv(rate: float) -> float:
            if rate <= -0.999999:
                return float('inf')
            total = 0.0
            for days, cf in flows:
                t = days / 365.0
                total += (-t * cf) / ((1.0 + rate) ** (t + 1.0))
            return total

        # Realistic bounds: -99% to +1000% annualized
        low = -0.99
        high = 10.0

        # Detect multiple zero crossings (sign changes) to warn about
        # ambiguous IRR when cashflows change sign multiple times.
        probe_points = [-0.99, -0.9, -0.5, -0.2, 0.0, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0]
        sign_changes = 0
        prev_f = npv(probe_points[0])
        for x in probe_points[1:]:
            f_x = npv(x)
            if isfinite(prev_f) and isfinite(f_x) and prev_f * f_x < 0:
                sign_changes += 1
            if isfinite(f_x):
                prev_f = f_x
        if sign_changes > 1:
            logger.warning(
                "IRR: NPV curve has %d zero crossings in [%.2f, %.2f] — "
                "multiple IRR solutions possible; returning the first root found.",
                sign_changes, low, high,
            )

        f_low = npv(low)
        f_high = npv(high)

        if isfinite(f_low) and isfinite(f_high) and (f_low == 0 or f_high == 0 or f_low * f_high < 0):
            if scipy_brentq is not None:
                try:
                    return float(scipy_brentq(npv, low, high, maxiter=200, xtol=1e-9))
                except Exception:
                    pass
            return self._bisection(npv, low, high)

        if scipy_newton is not None:
            try:
                value = float(scipy_newton(npv, x0=0.1, fprime=d_npv, maxiter=100, tol=1e-8))
                if low <= value <= high and isfinite(value):
                    return value
            except Exception:
                pass

        return self._search_bisection(npv)

    def _bisection(self, fn, low: float, high: float, max_iter: int = 200) -> float | None:
        f_low = fn(low)
        f_high = fn(high)
        if not isfinite(f_low) or not isfinite(f_high) or f_low * f_high > 0:
            return None
        for _ in range(max_iter):
            mid = (low + high) / 2.0
            f_mid = fn(mid)
            if not isfinite(f_mid):
                return None
            if abs(f_mid) < 1e-8:
                return mid
            if f_low * f_mid <= 0:
                high = mid
                f_high = f_mid
            else:
                low = mid
                f_low = f_mid
        return (low + high) / 2.0

    def _search_bisection(self, fn) -> float | None:
        low = -0.99
        probes = [-0.9, -0.5, -0.2, 0.0, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0]
        prev_x = low
        prev_f = fn(prev_x)
        for x in probes:
            f_x = fn(x)
            if isfinite(prev_f) and isfinite(f_x) and (prev_f == 0 or f_x == 0 or prev_f * f_x < 0):
                return self._bisection(fn, prev_x, x)
            prev_x = x
            prev_f = f_x
        return None
