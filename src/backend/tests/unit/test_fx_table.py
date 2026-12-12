"""repository/_fx.py: the one FX lookup of positions, cash, flows, fold and summary."""

from __future__ import annotations

from datetime import date

import pytest

from app.repository._fx import FxTable, fx_series_needed, load_fx_table, load_fx_tables

D1 = date(2026, 3, 2)
D2 = date(2026, 3, 9)
D3 = date(2026, 3, 16)

ROWS = [
    {"from_ccy": "USD", "price_date": D1, "rate": 0.90},
    {"from_ccy": "USD", "price_date": D2, "rate": 0.92},
    {"from_ccy": "GBP", "price_date": D2, "rate": 1.17},
    {"from_ccy": "GBP", "price_date": D3, "rate": 1.20},
]


def _table(base: str = "EUR", rows=ROWS) -> FxTable:
    return FxTable(base, rows)


def test_base_currency_is_one():
    fx = _table()
    assert fx.rate("EUR", D1) == 1.0
    assert fx.rate("eur", None) == 1.0
    assert fx.has_rate_on_or_before("EUR", date(2000, 1, 1))


def test_last_rate_on_or_before_the_day():
    fx = _table()
    assert fx.rate("USD", D1) == 0.90
    assert fx.rate("USD", date(2026, 3, 5)) == 0.90
    assert fx.rate("USD", D2) == 0.92
    assert fx.rate("USD", date(2027, 1, 1)) == 0.92
    assert fx.has_rate_on_or_before("USD", D1)


def test_day_before_the_first_rate_takes_the_earliest_rate_and_is_flaggable():
    fx = _table()
    early = date(2024, 1, 2)
    # Was 1.0: the nearest available rate is far closer.
    assert fx.rate("USD", early) == 0.90
    assert fx.rate_or_par("USD", early) == 0.90
    assert not fx.has_rate_on_or_before("USD", early)


def test_currency_without_a_series_is_none_and_par_is_one():
    fx = _table()
    assert fx.rate("JPY", D2) is None
    assert fx.rate_or_par("JPY", D2) == 1.0
    assert not fx.has_rate_on_or_before("JPY", D2)
    assert not fx.has_series("JPY")
    assert fx.has_series("USD") and fx.has_series("EUR")


def test_minor_units_use_the_major_series_times_the_factor():
    fx = _table()
    assert fx.rate("GBX", D2) == pytest.approx(0.01 * 1.17)
    assert fx.rate("GBX", D3) == pytest.approx(0.01 * 1.20)
    # Before the GBP series: the earliest GBP rate, flagged as GBP.
    assert fx.rate("GBX", D1) == pytest.approx(0.01 * 1.17)
    assert not fx.has_rate_on_or_before("GBX", D1)
    assert fx.series_currency("GBX") == "GBP"
    # No ZAR series: par is the factor (cents at par with rand), never 1:1.
    assert fx.rate("ZAC", D2) is None
    assert fx.rate_or_par("ZAC", D2) == 0.01


def test_minor_unit_of_the_base_is_the_factor_alone():
    fx = _table("GBP", [])
    assert fx.rate("GBX", D1) == 0.01
    assert fx.rate("GBP", D1) == 1.0
    assert fx.has_rate_on_or_before("GBX", D1)
    assert fx.series_currency("GBX") is None


def test_day_none_reads_the_latest_rate():
    fx = _table()
    assert fx.rate("USD", None) == 0.92


def test_rows_are_sorted_and_bad_or_foreign_rows_are_ignored():
    rows = [
        {"from_ccy": "USD", "price_date": D2, "rate": 0.92},
        {"from_ccy": "USD", "price_date": D1, "rate": 0.90},
        {"from_ccy": "USD", "price_date": D3, "rate": 0.0},
        {"from_ccy": "USD", "price_date": D3, "rate": float("nan")},
        # A rate into another base is not ours.
        {"from_ccy": "USD", "to_ccy": "CHF", "price_date": D1, "rate": 5.0},
        {"from_ccy": "usd", "to_ccy": "EUR ", "price_date": D3, "rate": 0.95},
    ]
    fx = FxTable("EUR", rows)
    assert fx.rate("USD", D1) == 0.90
    assert fx.rate("USD", date(2026, 3, 10)) == 0.92
    assert fx.rate("USD", D3) == 0.95


def test_fx_series_needed_maps_minor_units_and_skips_the_base():
    assert fx_series_needed(["EUR", "USD", "GBX", "GBP", None, "", "ILA"], "EUR") == {"USD", "GBP", "ILS"}
    assert fx_series_needed(["GBX", "GBP"], "GBP") == set()


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return list(self._rows)


class _Conn:
    def __init__(self, rows):
        self.rows = rows
        self.calls: list[tuple[str, dict]] = []

    def execute(self, statement, params):
        sql = " ".join(str(statement).split())
        self.calls.append((sql, params))
        assert "from fx_rates_1d" in sql
        return _Result([
            r for r in self.rows
            if r["from_ccy"] in set(params["from_ccy"]) and r["to_ccy"] in set(params["to_ccy"])
        ])


DB_ROWS = [
    {"from_ccy": "USD", "to_ccy": "EUR", "price_date": D1, "rate": 0.90},
    {"from_ccy": "GBP", "to_ccy": "EUR", "price_date": D1, "rate": 1.17},
    {"from_ccy": "EUR", "to_ccy": "USD", "price_date": D1, "rate": 1.10},
    {"from_ccy": "GBP", "to_ccy": "USD", "price_date": D1, "rate": 1.30},
    {"from_ccy": "USD", "to_ccy": "EUR", "price_date": D3, "rate": 0.95},
]


def test_load_fx_table_reads_the_major_series_whole_in_one_query():
    conn = _Conn(DB_ROWS)

    fx = load_fx_table(conn, ["USD", "GBX", "EUR", None], "EUR")

    assert len(conn.calls) == 1
    sql, params = conn.calls[0]
    # Minor units are fetched as their major; no upper date bound (the
    # earliest-rate fallback needs rates after the day).
    assert params == {"from_ccy": ["GBP", "USD"], "to_ccy": ["EUR"]}
    assert "price_date <" not in sql
    assert fx.rate("USD", date(2026, 3, 1)) == 0.90  # before the series: earliest
    assert fx.rate("USD", D3) == 0.95
    assert fx.rate("GBX", D1) == pytest.approx(0.0117)


def test_load_fx_table_runs_no_query_when_nothing_is_needed():
    conn = _Conn(DB_ROWS)

    fx = load_fx_table(conn, ["EUR", "eur", None], "EUR")

    assert conn.calls == []
    assert fx.rate("EUR", D1) == 1.0
    assert fx.rate("USD", D1) is None


def test_load_fx_tables_keeps_each_base_apart():
    conn = _Conn(DB_ROWS)

    tables = load_fx_tables(conn, {"EUR": {"USD"}, "USD": {"EUR", "GBX"}})

    assert len(conn.calls) == 1
    assert set(tables) == {"EUR", "USD"}
    assert tables["EUR"].rate("USD", D1) == 0.90
    # GBP was fetched for the USD portfolio only: the EUR table does not see it.
    assert tables["EUR"].rate("GBP", D1) is None
    assert tables["USD"].rate("EUR", D1) == 1.10
    assert tables["USD"].rate("GBX", D1) == pytest.approx(0.013)
