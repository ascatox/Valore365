"""TASK-41: quote_currency dalla valuta del provider e coppie FX richieste.

- /assets/ensure e l'auto-creazione dell'import CSV salvano la valuta del
  listing (GBp -> GBX), la valuta base senza dati dal provider;
- le coppie FX chieste ai provider passano per fx_series_currency (GBX ->
  GBP, nessuna coppia per GBX in un portafoglio GBP) e il backfill include le
  valute delle transazioni;
- il planner di scripts/realign_quote_currency.py, senza DB né rete.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.api.routes_assets import register_assets_routes
from app.models import AssetProviderSymbolRead, AssetRead
from app.repository._market_data_sync import MarketDataSyncMixin, fx_pairs_from_currencies
from app.services.csv_service import CsvImportService
from app.services.historical_service import HistoricalIngestionService


class _ProviderInfoClient:
    """get_asset_info with a fixed currency (or an exception); records the symbols asked."""

    def __init__(self, currency=None, error: Exception | None = None, quote_type="ETF") -> None:
        self.currency = currency
        self.error = error
        self.quote_type = quote_type
        self.info_calls: list[str] = []

    def get_asset_info(self, symbol: str):
        self.info_calls.append(symbol)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(symbol=symbol, currency=self.currency, quote_type=self.quote_type)


def _asset_read(asset_id: int, payload) -> AssetRead:
    return AssetRead(
        id=asset_id,
        symbol=payload.symbol,
        name=payload.name,
        asset_type=payload.asset_type,
        exchange_code=payload.exchange_code,
        exchange_name=payload.exchange_name,
        quote_currency=payload.quote_currency,
        isin=payload.isin,
        active=True,
        supports_fractions=True,
    )


# --- /assets/ensure ---------------------------------------------------------


class _EnsureCreateRepo:
    def __init__(self, base_currency: str = "EUR", existing: bool = False) -> None:
        self.base_currency = base_currency
        self.existing = existing
        self.created: list = []
        self.upserts: list[tuple[int, str, str]] = []

    def get_portfolio_base_currency(self, portfolio_id: int, user_id: str | None = None) -> str:
        return self.base_currency

    def find_asset_by_symbol(self, symbol: str):
        if self.existing:
            return {"id": 9, "symbol": symbol}
        return None

    def get_asset(self, asset_id: int) -> AssetRead:
        return AssetRead(
            id=asset_id, symbol="SE15", name="SE15", asset_type="etf", exchange_code=None,
            exchange_name=None, quote_currency="EUR", isin=None, active=True, supports_fractions=True,
        )

    def create_asset(self, payload) -> AssetRead:
        self.created.append(payload)
        return _asset_read(100 + len(self.created), payload)

    def upsert_asset_provider_symbol(self, payload):
        self.upserts.append((payload.asset_id, payload.provider, payload.provider_symbol))
        return AssetProviderSymbolRead(
            asset_id=payload.asset_id, provider=payload.provider, provider_symbol=payload.provider_symbol,
        )


def _ensure(monkeypatch, repo, provider_client, **body):
    monkeypatch.setattr("app.api.routes_assets.make_finance_client", lambda settings: provider_client)
    app = FastAPI()
    router = APIRouter(prefix="/api")
    register_assets_routes(
        router,
        repo,
        SimpleNamespace(finance_provider="yfinance"),
        object(),
        justetf_client=object(),
        historical_service=object(),
        ensure_target_allocation_enabled=lambda: None,
    )
    app.include_router(router)
    payload = {"source": "provider", "symbol": "SE15", "provider": "yfinance", "provider_symbol": "SE15.L", **body}
    return TestClient(app).post("/api/assets/ensure", json=payload)


@pytest.mark.parametrize(
    ("provider_currency", "expected"),
    [("USD", "USD"), ("GBP", "GBP"), ("GBp", "GBX"), ("EUR", "EUR"), (None, "EUR"), ("", "EUR"), ("N/A", "EUR")],
)
def test_ensure_asset_stores_the_provider_listing_currency(monkeypatch, provider_currency, expected):
    repo = _EnsureCreateRepo()
    client = _ProviderInfoClient(currency=provider_currency)

    response = _ensure(monkeypatch, repo, client, portfolio_id=1)

    assert response.status_code == 200
    assert response.json()["created"] is True
    assert repo.created[0].quote_currency == expected
    # Read on the symbol the asset is priced with, not the bare ticker.
    assert client.info_calls == ["SE15.L"]
    assert repo.upserts == [(101, "yfinance", "SE15.L")]


def test_ensure_asset_falls_back_to_the_portfolio_base_when_the_provider_fails(monkeypatch):
    repo = _EnsureCreateRepo(base_currency="GBP")
    client = _ProviderInfoClient(error=RuntimeError("provider down"))

    response = _ensure(monkeypatch, repo, client, portfolio_id=1)

    assert response.status_code == 200
    assert repo.created[0].quote_currency == "GBP"
    assert repo.created[0].asset_type == "stock"


def test_ensure_asset_keeps_quote_type_detection(monkeypatch):
    repo = _EnsureCreateRepo()
    client = _ProviderInfoClient(currency="USD", quote_type="ETF")

    _ensure(monkeypatch, repo, client)

    assert repo.created[0].asset_type == "etf"
    assert repo.created[0].quote_currency == "USD"


def test_ensure_existing_asset_makes_no_provider_info_call(monkeypatch):
    repo = _EnsureCreateRepo(existing=True)
    client = _ProviderInfoClient(currency="USD")

    response = _ensure(monkeypatch, repo, client)

    assert response.status_code == 200
    assert response.json()["created"] is False
    assert repo.created == []
    assert client.info_calls == []


# --- CSV import: auto-created assets ------------------------------------------


class _CsvRepo:
    """Commit-time repository: no asset matches the ISIN, so commit creates one."""

    def __init__(self, preview_data, *, known_isin: bool = False, known_symbol: bool = False) -> None:
        self.preview_data = preview_data
        self.known_isin = known_isin
        self.known_symbol = known_symbol
        self.created: list = []
        self.mappings: list[tuple[int, str]] = []
        self.transactions: list = []

    def get_csv_import_batch(self, batch_id, user_id):
        return {"status": "pending", "portfolio_id": 1, "preview_data": self.preview_data}

    def search_assets(self, query):
        if self.known_isin:
            return [{"id": 7, "isin": query, "name": "Known"}]
        return []

    def get_portfolio_base_currency(self, portfolio_id, user_id=None):
        return "EUR"

    def find_asset_by_symbol(self, symbol):
        return {"id": 8, "symbol": symbol} if self.known_symbol else None

    def create_asset(self, payload):
        self.created.append(payload)
        return _asset_read(50 + len(self.created), payload)

    def create_asset_provider_symbol(self, payload):
        self.mappings.append((payload.asset_id, payload.provider_symbol))

    def commit_csv_import_batch(self, batch_id, user_id, rows):
        self.transactions.extend(payload for _, payload in rows)
        return list(range(1, len(rows) + 1))


class _CsvFinanceClient(_ProviderInfoClient):
    def __init__(self, provider_symbol: str | None = "SE15.L", **kwargs) -> None:
        super().__init__(**kwargs)
        self.provider_symbol = provider_symbol

    def search_symbols(self, query):
        if self.provider_symbol is None:
            return []
        return [SimpleNamespace(symbol=self.provider_symbol)]


def _preview_row():
    return [{
        "row_number": 1,
        "valid": True,
        "trade_at": "2026-10-13T00:00:00",
        "isin": "IE00B3VTML14",
        "titolo": "ISHARES SE15",
        "side": "buy",
        "quantity": 10.0,
        "price": 87.73,
        "trade_currency": "EUR",
        "asset_id": None,
    }]


def _csv_commit(repo, client):
    service = CsvImportService(repo)
    service.finance_client = client
    result = service.commit_batch(1, "user")
    assert result.errors == []
    return result


@pytest.mark.parametrize(
    ("provider_currency", "expected"),
    [("USD", "USD"), ("GBP", "GBP"), ("GBp", "GBX"), ("EUR", "EUR"), (None, "EUR")],
)
def test_csv_auto_created_asset_takes_the_provider_listing_currency(provider_currency, expected):
    repo = _CsvRepo(_preview_row())
    client = _CsvFinanceClient(currency=provider_currency)

    _csv_commit(repo, client)

    assert repo.created[0].symbol == "SE15.L"
    assert repo.created[0].quote_currency == expected
    assert client.info_calls == ["SE15.L"]
    # The transaction keeps the trade currency of the imported row.
    assert repo.transactions[0].trade_currency == "EUR"


def test_csv_auto_create_falls_back_to_base_when_the_provider_fails():
    repo = _CsvRepo(_preview_row())
    client = _CsvFinanceClient(error=RuntimeError("provider down"))

    _csv_commit(repo, client)

    assert repo.created[0].quote_currency == "EUR"


def test_csv_auto_create_without_provider_symbol_makes_no_info_call():
    repo = _CsvRepo(_preview_row())
    client = _CsvFinanceClient(provider_symbol=None, currency="USD")

    _csv_commit(repo, client)

    assert repo.created[0].symbol == "IE00B3VTML14"
    assert repo.created[0].quote_currency == "EUR"
    assert client.info_calls == []


@pytest.mark.parametrize("known", ["isin", "symbol"])
def test_csv_existing_asset_makes_no_info_call(known):
    repo = _CsvRepo(_preview_row(), known_isin=known == "isin", known_symbol=known == "symbol")
    client = _CsvFinanceClient(currency="USD")

    _csv_commit(repo, client)

    assert repo.created == []
    assert client.info_calls == []


# --- FX pairs requested from the providers ------------------------------------


def test_fx_pairs_map_minor_units_and_skip_unneeded_pairs():
    rows = [
        ("GBX", "EUR"),   # pence into EUR: the GBP series
        ("GBP", "EUR"),
        ("USD", "EUR"),
        ("usd", "eur"),   # duplicate once upper-cased
        ("GBX", "GBP"),   # pence into a GBP portfolio: factor alone, no pair
        ("ZAC", "USD"),   # cents of rand: the ZAR series
        ("EUR", "EUR"),
        (None, "EUR"),
        ("", "EUR"),
    ]

    assert fx_pairs_from_currencies(rows) == [("GBP", "EUR"), ("USD", "EUR"), ("ZAR", "USD")]


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def all(self):
        return self._rows


class _Conn:
    def __init__(self, rows) -> None:
        self.rows = rows
        self.params: list = []

    def execute(self, statement, params=None):
        self.params.append(params)
        return _Result(self.rows)


class _Engine:
    def __init__(self, rows) -> None:
        self.conn = _Conn(rows)

    def begin(self):
        conn = self.conn

        class _Ctx:
            def __enter__(self):
                return conn

            def __exit__(self, *exc):
                return False

        return _Ctx()


class _SyncRepo(MarketDataSyncMixin):
    def __init__(self, rows) -> None:
        self.engine = _Engine(rows)


def test_get_fx_pairs_in_use_maps_currencies_to_their_series():
    repo = _SyncRepo([
        {"from_ccy": "GBX", "to_ccy": "EUR"},
        {"from_ccy": "GBP", "to_ccy": "EUR"},
        {"from_ccy": "GBX", "to_ccy": "GBP"},
        {"from_ccy": "USD", "to_ccy": "EUR"},
    ])

    assert repo.get_fx_pairs_in_use() == [("GBP", "EUR"), ("USD", "EUR")]


def test_get_trade_currencies_for_portfolio_reads_one_portfolio():
    repo = _SyncRepo([{"ccy": "EUR"}, {"ccy": "USD"}])

    assert repo.get_trade_currencies_for_portfolio(3) == ["EUR", "USD"]
    assert repo.engine.conn.params == [{"portfolio_id": 3}]


class _Asset:
    def __init__(self, asset_id: int, symbol: str) -> None:
        self.asset_id = asset_id
        self.symbol = symbol
        self.provider_symbol = symbol


class _BackfillRepo:
    def __init__(self, base="EUR", quote=None, trade=None, with_trade_reader=True) -> None:
        self.base = base
        self.quote = quote or {1: "USD"}
        self.trade = trade or []
        self.fx_upserts: list[tuple[str, str, int]] = []
        if with_trade_reader:
            self.get_trade_currencies_for_portfolio = lambda portfolio_id: list(self.trade)

    def get_assets_for_price_refresh(self, provider, portfolio_id=None, asset_scope="target", user_id=None):
        return [_Asset(aid, f"A{aid}.L") for aid in self.quote]

    def get_asset_pricing_symbol(self, asset_id, provider):
        return SimpleNamespace(asset_id=asset_id, symbol=f"A{asset_id}", provider_symbol=f"A{asset_id}.L")

    def get_portfolio_base_currency(self, portfolio_id, user_id=None):
        return self.base

    def get_quote_currencies_for_assets(self, asset_ids):
        return {aid: self.quote[aid] for aid in asset_ids if aid in self.quote}

    def get_latest_close_price(self, asset_id):
        return None

    def batch_upsert_price_bars_1d(self, **kwargs):
        pass

    def batch_upsert_fx_rates_1d(self, *, from_ccy, to_ccy, provider, rows):
        self.fx_upserts.append((from_ccy, to_ccy, len(rows)))


class _Bar:
    def __init__(self, day) -> None:
        self.day = day
        self.open = self.high = self.low = self.close = 10.0
        self.volume = 1.0


class _FxClient:
    def __init__(self, rate: float = 1.17) -> None:
        self.rate = rate
        self.fx_calls: list[tuple[str, str, str | None]] = []

    def get_daily_bars(self, symbol, outputsize=365, *, start_date=None, end_date=None, **kwargs):
        return [_Bar(date.today())]

    def get_daily_fx_rates(self, from_currency, to_currency, outputsize=365, *, start_date=None, end_date=None, **kwargs):
        self.fx_calls.append((from_currency, to_currency, start_date))
        return [SimpleNamespace(day=date.today(), rate=self.rate)]


class _Settings:
    finance_provider = "yfinance"
    price_validation_max_daily_change_pct = 50.0
    price_validation_max_ohlc_spread_pct = 100.0
    price_validation_ohlc_range_tolerance_pct = 2.0
    price_validation_fx_min_rate = 1e-7
    price_validation_fx_max_rate = 1e7
    price_backfill_max_workers = 2


def _backfill(monkeypatch, repo, client, days=365):
    import app.services.historical_service as mod

    monkeypatch.setattr(mod, "make_finance_client", lambda settings: client)
    return HistoricalIngestionService(_Settings(), repo).backfill_daily(portfolio_id=1, days=days, asset_scope="all")


def test_backfill_daily_requests_the_major_series_for_pence(monkeypatch):
    client = _FxClient()
    repo = _BackfillRepo(base="EUR", quote={1: "GBX", 2: "GBP", 3: "EUR"})

    result = _backfill(monkeypatch, repo, client)

    assert [(f, t) for f, t, _ in client.fx_calls] == [("GBP", "EUR")]
    assert [(i.from_currency, i.to_currency) for i in result.fx_items] == [("GBP", "EUR")]
    assert repo.fx_upserts == [("GBP", "EUR", 1)]


def test_backfill_daily_requests_no_pair_for_pence_in_a_gbp_portfolio(monkeypatch):
    client = _FxClient()
    repo = _BackfillRepo(base="GBP", quote={1: "GBX", 2: "GBP"})

    result = _backfill(monkeypatch, repo, client)

    assert client.fx_calls == []
    assert result.fx_pairs_refreshed == 0


def test_backfill_daily_includes_trade_only_currencies_in_the_same_window(monkeypatch):
    client = _FxClient()
    repo = _BackfillRepo(base="EUR", quote={1: "EUR"}, trade=["EUR", "USD", "GBX"])

    result = _backfill(monkeypatch, repo, client, days=2000)

    pairs = sorted((f, t) for f, t, _ in client.fx_calls)
    assert pairs == [("GBP", "EUR"), ("USD", "EUR")]
    assert {start for _, _, start in client.fx_calls} == {result.start_date.isoformat()}
    assert result.start_date == date.today() - timedelta(days=1999)


def test_backfill_daily_without_trade_currency_reader_uses_quote_currencies(monkeypatch):
    client = _FxClient()
    repo = _BackfillRepo(base="EUR", quote={1: "USD"}, with_trade_reader=False)

    _backfill(monkeypatch, repo, client)

    assert [(f, t) for f, t, _ in client.fx_calls] == [("USD", "EUR")]


def test_backfill_daily_stores_idr_rates(monkeypatch):
    client = _FxClient(rate=0.00006)
    repo = _BackfillRepo(base="EUR", quote={1: "IDR"})

    _backfill(monkeypatch, repo, client)

    assert repo.fx_upserts == [("IDR", "EUR", 1)]


@pytest.mark.parametrize(
    ("base", "quote", "expected"),
    [("EUR", "GBX", [("GBP", "EUR")]), ("GBP", "GBX", []), ("EUR", "EUR", []), ("EUR", "USD", [("USD", "EUR")])],
)
def test_single_asset_backfill_maps_the_quote_currency(monkeypatch, base, quote, expected):
    import app.services.historical_service as mod

    client = _FxClient()
    repo = _BackfillRepo(base=base, quote={1: quote})
    monkeypatch.setattr(mod, "make_finance_client", lambda settings: client)

    HistoricalIngestionService(_Settings(), repo).backfill_single_asset(asset_id=1, portfolio_id=1, days=365)

    assert [(f, t) for f, t, _ in client.fx_calls] == expected
    assert [(f, t) for f, t, _ in repo.fx_upserts] == expected


# --- scripts/realign_quote_currency.py ----------------------------------------


_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "realign_quote_currency.py"


@pytest.fixture(scope="module")
def realign():
    spec = importlib.util.spec_from_file_location("realign_quote_currency", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    # Registered before exec: the dataclass resolves its annotations through sys.modules.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def _asset(asset_id, symbol, stored, portfolios=(1,), provider_symbol=None):
    return {
        "id": asset_id,
        "symbol": symbol,
        "quote_currency": stored,
        "provider_symbol": provider_symbol or symbol,
        "portfolio_ids": list(portfolios),
    }


def test_plan_realignment_lists_only_assets_whose_currency_differs(realign):
    assets = [
        _asset(1, "SE15.L", "EUR", portfolios=(2, 1, 2)),
        _asset(2, "IBTM.L", "EUR", portfolios=(1,)),
        _asset(3, "VWCE.MI", "EUR"),
        _asset(4, "AAPL", "USD"),
        _asset(5, "XYZ.L", "EUR"),
        _asset(6, "NOPE.L", "EUR"),
        _asset(7, "OLD.L", "EUR "),  # char(3) padding
    ]
    provider = {
        1: "GBP",
        2: "GBp",     # pence -> GBX
        3: "EUR",     # same currency: no change
        4: "usd",     # same once upper-cased
        5: None,      # unknown: no change
        6: "",        # unknown: no change
        7: "EUR",
        # 8 missing on purpose
    }

    changes = realign.plan_realignment(assets + [_asset(8, "MISS.L", "EUR")], provider)

    assert [(c.asset_id, c.symbol, c.stored, c.provider) for c in changes] == [
        (1, "SE15.L", "EUR", "GBP"),
        (2, "IBTM.L", "EUR", "GBX"),
    ]
    assert changes[0].portfolio_ids == (1, 2)
    assert changes[0].portfolios == 2
    assert realign.affected_portfolios(changes) == [1, 2]


def test_plan_realignment_rejects_invalid_provider_codes(realign):
    changes = realign.plan_realignment(
        [_asset(1, "A.L", "EUR"), _asset(2, "B.L", "EUR")],
        {1: "GBPX", 2: "12$"},
    )

    assert changes == []


def test_plan_realignment_keeps_the_provider_symbol(realign):
    changes = realign.plan_realignment(
        [_asset(1, "SE15", "EUR", provider_symbol="SE15.L")],
        {1: "GBP"},
    )

    assert changes[0].provider_symbol == "SE15.L"


def test_backfill_instructions_use_the_daily_backfill_route(realign):
    assert realign.backfill_instructions([3, 7]) == [
        "  POST /api/prices/backfill-daily?portfolio_id=3&days=2000&asset_scope=all",
        "  POST /api/prices/backfill-daily?portfolio_id=7&days=2000&asset_scope=all",
    ]


# --- get_fx_table: the shared FX lookup for routes (rebalance preview) ---------


def _utilities_repo(rows):
    from app.repository._utilities import UtilitiesMixin

    class _UtilRepo(UtilitiesMixin):
        def __init__(self) -> None:
            self.engine = _Engine(rows)

    return _UtilRepo()


def test_get_fx_table_makes_no_query_when_no_series_is_needed():
    repo = _utilities_repo([])
    repo.engine.begin = lambda: (_ for _ in ()).throw(AssertionError("no query expected"))

    fx = repo.get_fx_table(["GBP", "GBX", None], "GBP")

    assert fx.rate("GBP", None) == 1.0
    assert fx.rate("GBX", None) == pytest.approx(0.01)


def test_get_fx_table_reads_the_series_and_converts_minor_units():
    repo = _utilities_repo([
        {"from_ccy": "GBP", "to_ccy": "EUR", "price_date": date(2026, 12, 9), "rate": 1.18},
        {"from_ccy": "GBP", "to_ccy": "EUR", "price_date": date(2026, 12, 10), "rate": 1.20},
    ])

    fx = repo.get_fx_table(["GBX", "USD", "EUR"], "EUR")

    assert fx.rate("GBX", None) == pytest.approx(0.012)
    assert fx.rate("GBP", None) == pytest.approx(1.20)
    assert fx.rate("USD", None) is None
    assert repo.engine.conn.params == [{"from_ccy": ["GBP", "USD"], "to_ccy": ["EUR"]}]


# --- search_asset_info: provider_currency dai metadati salvati (D-LSE-QUOTE-CURRENCY) ---


def _asset_info_repo(quote_currency: str, raw_info):
    from unittest.mock import MagicMock

    repo = MagicMock()
    repo.get_positions.return_value = [SimpleNamespace(symbol="CSX5.L", asset_id=7)]
    repo.get_asset.return_value = SimpleNamespace(
        id=7, symbol="CSX5.L", name="iShares Core EURO STOXX 50", asset_type="etf",
        quote_currency=quote_currency, isin="IE0008471009",
    )
    repo.get_asset_metadata.return_value = (
        None if raw_info is _NO_META else SimpleNamespace(description=None, raw_info=raw_info)
    )
    repo.get_etf_enrichment.return_value = None
    return repo


_NO_META = object()


@pytest.mark.parametrize(
    ("raw_info", "expected"),
    [
        ({"currency": "EUR"}, "EUR"),
        ({"currency": "GBp"}, "GBX"),
        ('{"currency": "usd"}', "USD"),
        ({"currency": ""}, None),
        ({"currency": 12}, None),
        ({}, None),
        (None, None),
        ("not json", None),
        (_NO_META, None),
    ],
)
def test_search_asset_info_exposes_the_stored_provider_currency(raw_info, expected):
    from unittest.mock import MagicMock

    import app.copilot_tools as copilot_tools

    repo = _asset_info_repo("EUR", raw_info)
    out = copilot_tools._search_asset_info({"symbol": "CSX5.L"}, repo, MagicMock(), 1, "u")

    assert out["currency"] == "EUR"
    assert out["provider_currency"] == expected
