"""One FX lookup for every valuation path.

Positions (cost basis and market value), the current cash, the external
cashflows, the valuation fold of the performance and the summary all convert
with ``FxTable.rate``, so the same amount on the same day gets the same rate
everywhere (cash, flows, valuation and positions stay consistent).

value_in_base = amount x rate, with fx_rates_1d(from_ccy, to_ccy, price_date,
rate) read into one base currency.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date

from sqlalchemy import text

from ..currency import fx_series_currency, fx_source


def _code(value) -> str:
    return str(value or "").strip().upper()


class FxTable:
    """FX series of several currencies into one base currency.

    ``rate(currency, day)``:

    - 1.0 for the base currency;
    - minor units (GBX, ILA, ZAC, see ``app.currency``) go through their
      major currency: factor x the major's rate, the factor alone when the
      major is the base (GBX into a GBP portfolio is 0.01);
    - the last rate on or before ``day``;
    - when ``day`` precedes the first stored rate, the earliest stored rate:
      the nearest one available. Backfills cover about a year, and the old
      1.0 turned every older trade or price into a 1:1 conversion;
    - None only when the currency has no series at all.

    ``has_rate_on_or_before`` tells the earliest-rate approximation apart,
    so callers keep flagging it (TASK-47). ``day=None`` reads the latest rate.
    """

    def __init__(self, base_currency: str, rows: Iterable[Mapping]) -> None:
        self.base_currency = _code(base_currency)
        points: dict[str, list[tuple[date, float]]] = defaultdict(list)
        for row in rows:
            to_ccy = row.get("to_ccy") if hasattr(row, "get") else None
            if to_ccy is not None and _code(to_ccy) != self.base_currency:
                continue
            rate = row["rate"]
            if rate is None:
                continue
            rate = float(rate)
            if not math.isfinite(rate) or rate <= 0:
                continue
            points[_code(row["from_ccy"])].append((row["price_date"], rate))
        self._dates: dict[str, list[date]] = {}
        self._rates: dict[str, list[float]] = {}
        for ccy, series in points.items():
            series.sort(key=lambda point: point[0])
            self._dates[ccy] = [d for d, _ in series]
            self._rates[ccy] = [r for _, r in series]

    def series_currency(self, currency: str) -> str | None:
        """The currency whose series converts ``currency`` (None: none needed)."""
        return fx_series_currency(currency, self.base_currency)

    def has_series(self, currency: str) -> bool:
        """True when ``currency`` can be converted (base, minor of the base, or a stored series)."""
        major = self.series_currency(currency)
        return major is None or bool(self._dates.get(major))

    def rate(self, currency: str, day: date | None) -> float | None:
        major, factor = fx_source(currency)
        if major == self.base_currency:
            return factor
        dates = self._dates.get(major)
        if not dates:
            return None
        if day is None:
            idx = len(dates) - 1
        else:
            # Before the first stored rate: the earliest one (idx 0).
            idx = max(bisect_right(dates, day) - 1, 0)
        return factor * self._rates[major][idx]

    def rate_or_par(self, currency: str, day: date | None) -> float:
        """``rate``, or par when the currency has no series at all.

        Par is 1.0 for a major currency (the historical fallback, which the
        cash reports in ``fx_missing_currencies``) and the minor-unit factor
        for GBX / ILA / ZAC (pence at par with pounds, never 1:1).
        """
        rate = self.rate(currency, day)
        if rate is not None:
            return rate
        return fx_source(currency)[1]

    def has_rate_on_or_before(self, currency: str, day: date | None) -> bool:
        """True when ``rate`` is a real rate of ``day`` (not the earliest-rate fallback)."""
        major = self.series_currency(currency)
        if major is None:
            return True
        dates = self._dates.get(major)
        if not dates:
            return False
        if day is None:
            return True
        return dates[0] <= day


def fx_series_needed(currencies: Iterable[str | None], base_currency: str) -> set[str]:
    """The FX series (from currencies) to load to convert ``currencies`` into the base."""
    needed: set[str] = set()
    for currency in currencies:
        if not currency:
            continue
        major = fx_series_currency(str(currency), base_currency)
        if major:
            needed.add(major)
    return needed


def load_fx_tables(conn, needs: Mapping[str, Iterable[str | None]]) -> dict[str, FxTable]:
    """One FxTable per base currency (keyed as in ``needs``), from a single query.

    ``needs``: base currency -> currencies to convert into it (trade and
    quote currencies; minor units are mapped to their major series). The
    whole series is read, with no upper date bound: the earliest-rate
    fallback needs rates dated after the day being converted, and a series
    is one row per day.
    """
    majors_by_base: dict[str, set[str]] = defaultdict(set)
    for base, currencies in needs.items():
        majors_by_base[_code(base)].update(fx_series_needed(currencies, base))

    rows_by_base: dict[str, list[Mapping]] = defaultdict(list)
    from_ccys = sorted({ccy for majors in majors_by_base.values() for ccy in majors})
    to_ccys = sorted(base for base, majors in majors_by_base.items() if majors)
    if from_ccys:
        rows = conn.execute(
            text(
                """
                select from_ccy, to_ccy, price_date, rate::float8 as rate
                from fx_rates_1d
                where from_ccy = any(:from_ccy)
                  and to_ccy = any(:to_ccy)
                order by from_ccy asc, price_date asc
                """
            ),
            {"from_ccy": from_ccys, "to_ccy": to_ccys},
        ).mappings().all()
        single_base = to_ccys[0] if len(to_ccys) == 1 else None
        for row in rows:
            to_ccy = row.get("to_ccy")
            base_code = _code(to_ccy) if to_ccy is not None else single_base
            if base_code is None or _code(row["from_ccy"]) not in majors_by_base.get(base_code, ()):
                continue
            rows_by_base[base_code].append(row)

    return {base: FxTable(base, rows_by_base.get(_code(base), [])) for base in needs}


def load_fx_table(conn, currencies: Iterable[str | None], base_currency: str) -> FxTable:
    """The FxTable converting ``currencies`` into ``base_currency`` (see load_fx_tables)."""
    return load_fx_tables(conn, {base_currency: currencies})[base_currency]
