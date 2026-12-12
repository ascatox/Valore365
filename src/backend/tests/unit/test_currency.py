"""app.currency: provider currency strings, minor units and the FX series to use."""

from __future__ import annotations

import pytest

from app.currency import MINOR_UNITS, fx_series_currency, fx_source, normalize_provider_currency


def test_minor_units_table():
    assert MINOR_UNITS == {"GBX": ("GBP", 0.01), "ILA": ("ILS", 0.01), "ZAC": ("ZAR", 0.01)}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Pence: Yahoo 'GBp', and the GBX / GBx spellings.
        ("GBp", "GBX"),
        ("GBX", "GBX"),
        ("GBx", "GBX"),
        (" GBp ", "GBX"),
        # Pounds stay pounds.
        ("GBP", "GBP"),
        # Agorot and South African cents.
        ("ILA", "ILA"),
        ("ILa", "ILA"),
        ("ZAc", "ZAC"),
        ("ZAC", "ZAC"),
        # Plain 3-letter codes are upper-cased.
        ("usd", "USD"),
        ("Eur", "EUR"),
        (" chf ", "CHF"),
        ("ILS", "ILS"),
        ("ZAR", "ZAR"),
    ],
)
def test_normalize_provider_currency(raw, expected):
    assert normalize_provider_currency(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   ", "US", "USDT", "U$D", "12A", "€UR", "ÈUR"])
def test_normalize_provider_currency_rejects_non_codes(raw):
    assert normalize_provider_currency(raw) is None


@pytest.mark.parametrize(
    ("currency", "expected"),
    [
        ("GBX", ("GBP", 0.01)),
        ("gbx", ("GBP", 0.01)),
        ("ILA", ("ILS", 0.01)),
        ("ZAC", ("ZAR", 0.01)),
        ("USD", ("USD", 1.0)),
        ("usd", ("USD", 1.0)),
        ("GBP", ("GBP", 1.0)),
    ],
)
def test_fx_source(currency, expected):
    assert fx_source(currency) == expected


@pytest.mark.parametrize(
    ("currency", "base", "expected"),
    [
        # Same currency: no series.
        ("EUR", "EUR", None),
        ("eur", "EUR", None),
        # Minor unit of the base: the factor alone, no series.
        ("GBX", "GBP", None),
        ("ILA", "ILS", None),
        # Minor unit into another base: the major's series.
        ("GBX", "EUR", "GBP"),
        ("ZAC", "USD", "ZAR"),
        # Plain currencies.
        ("USD", "EUR", "USD"),
        ("GBP", "EUR", "GBP"),
        ("usd", "eur", "USD"),
    ],
)
def test_fx_series_currency(currency, base, expected):
    assert fx_series_currency(currency, base) == expected
