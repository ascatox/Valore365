from datetime import UTC, datetime

from app.constants.market_symbols import MARKET_SYMBOLS
from app.services.market_hours import is_market_open


def test_etf_category_is_first_with_vwce():
    first_key = next(iter(MARKET_SYMBOLS))
    assert first_key == "etf"
    assert MARKET_SYMBOLS["etf"]["label"] == "ETF"
    assert MARKET_SYMBOLS["etf"]["symbols"][0] == ("VWCE.MI", "Vanguard FTSE All-World")


def test_vwce_follows_borsa_italiana_hours():
    assert is_market_open("VWCE.MI", datetime(2026, 10, 28, 10, 0, tzinfo=UTC)) is True
    assert is_market_open("VWCE.MI", datetime(2026, 10, 28, 22, 0, tzinfo=UTC)) is False
