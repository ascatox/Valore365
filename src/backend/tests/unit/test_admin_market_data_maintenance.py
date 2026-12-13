"""TASK-41 / TASK-100: manutenzione dei dati di mercato dall'area Admin.

- valuta di quotazione: anteprima senza scritture, applicazione che ricalcola il
  piano lato server sui soli id ricevuti, update condizionale, storico FX delle
  coppie delle nuove valute (fx_series_currency);
- ricostruzione dello storico: sincronizzazione in background con la finestra
  forzata per barre e cambi (202/409), stato; la sincronizzazione normale resta
  limitata da market_data_sync_max_lookback_days;
- require_admin su ogni endpoint, registrazione nell'app vera, migrazione.

Nessun database né rete: repository, client del provider e storico sono fake.
"""

from __future__ import annotations

import threading
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.api.routes_admin_maintenance import register_admin_maintenance_routes
from app.auth import AuthContext, require_admin, require_auth
from app.errors import AppError
from app.repository import PricingAsset
from app.services import market_data_sync as mds
from app.services.historical_service import FxRatesJobResult
from app.services.quote_currency_realign import (
    FX_HISTORY_DAYS,
    NOT_APPLIED_CHANGED,
    NOT_APPLIED_NO_CHANGE,
    SKIP_NO_PROVIDER_SYMBOL,
    SKIP_PROVIDER_ERROR,
    QuoteCurrencyRealignService,
    fx_pairs_for_changes,
    plan_realignment,
)
from tests.unit.test_task54_market_data_sync import (
    AAPL,
    TUESDAY_NIGHT,
    VWCE,
    Clock,
    FakeHistorical,
    FakeSyncRepo,
    SharedAdvisoryLock,
    _service,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
PREVIEW = "/api/admin/assets/quote-currency"
APPLY = "/api/admin/assets/quote-currency/apply"
REBUILD = "/api/admin/market-data/rebuild-history"
ADMIN = AuthContext(user_id="admin", org_id=None, email=None, claims={})
SECRET = "apikey=super-secret-value"


# --- fakes: riallineamento della valuta ------------------------------------------


def _row(asset_id, symbol, stored, *, provider_symbol=None, portfolios=(1,), bases=("EUR",)):
    return {
        "id": asset_id,
        "symbol": symbol,
        "quote_currency": stored,
        "provider_symbol": provider_symbol or symbol,
        "portfolio_ids": list(portfolios),
        "base_currencies": list(bases),
    }


def _rows():
    return [
        _row(1, "AAPL", "EUR"),                                                  # USD
        _row(2, "SE15", "EUR", provider_symbol="SE15.L", portfolios=(1, 2), bases=("EUR", "GBP")),  # GBp
        _row(3, "VWCE.MI", "EUR"),                                               # same currency
        _row(4, "BAD.L", "EUR"),                                                 # provider error
        _row(5, "IT0005398406", "EUR"),                                          # ISIN only
        _row(6, "NOPE.L", "EUR "),                                               # no currency (char(3) padding)
    ]


class FakeRealignRepo:
    """Candidates and the conditional update on in-memory rows."""

    def __init__(self, rows) -> None:
        self.rows = {r["id"]: dict(r) for r in rows}
        self.candidate_calls: list[dict] = []
        self.update_calls: list[list[tuple]] = []
        self.changed_meanwhile: dict[int, str] = {}

    def get_quote_currency_candidates(self, provider, *, asset_ids=None, limit=0):
        self.candidate_calls.append({"provider": provider, "asset_ids": asset_ids, "limit": limit})
        rows = [dict(r) for aid, r in sorted(self.rows.items()) if asset_ids is None or aid in asset_ids]
        return rows[:limit] if limit else rows

    def apply_quote_currency_changes(self, changes):
        changes = list(changes)
        self.update_calls.append(changes)
        # Someone changed these rows after the plan was read.
        for asset_id, value in self.changed_meanwhile.items():
            self.rows[asset_id]["quote_currency"] = value
        applied = []
        for asset_id, old, new in changes:
            row = self.rows.get(asset_id)
            if row is not None and row["quote_currency"].strip().upper() == old:
                row["quote_currency"] = new
                applied.append(asset_id)
        return applied


class FakeInfoClient:
    def __init__(self, currencies) -> None:
        self.currencies = currencies
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def get_asset_info(self, symbol):
        with self._lock:
            self.calls.append(symbol)
        value = self.currencies[symbol]
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(symbol=symbol, currency=value)


PROVIDER_CURRENCIES = {
    "AAPL": "USD",
    "SE15.L": "GBp",
    "VWCE.MI": "EUR",
    "BAD.L": RuntimeError(f"HTTP 500 for https://example.test/info?{SECRET}"),
    "NOPE.L": "N/A",
}


class FakeFxHistorical:
    def __init__(self, fail=(), raise_exc=None) -> None:
        self.fail = set(fail)
        self.raise_exc = raise_exc
        self.calls: list[dict] = []

    def refresh_recent_fx_rates(self, pairs, *, days, now=None):
        self.calls.append({"pairs": list(pairs), "days": days})
        if self.raise_exc is not None:
            raise self.raise_exc
        result = FxRatesJobResult(requested=len(pairs))
        for from_ccy, to_ccy in pairs:
            label = f"{from_ccy}/{to_ccy}"
            (result.failed if label in self.fail else result.updated).append(label)
        return result


def _settings(**overrides):
    values = dict(finance_provider="yfinance", price_backfill_max_workers=2)
    values.update(overrides)
    return SimpleNamespace(**values)


def _realign(rows=None, currencies=None, historical=None, **settings):
    repo = FakeRealignRepo(_rows() if rows is None else rows)
    client = FakeInfoClient(PROVIDER_CURRENCIES if currencies is None else currencies)
    historical = historical or FakeFxHistorical()
    service = QuoteCurrencyRealignService(
        _settings(**settings), repo, historical, client_factory=lambda _settings: client,
    )
    return service, repo, client, historical


class _NoSync:
    """market_data_sync that must never be called (realign tests)."""

    def __getattr__(self, name):
        raise AssertionError(f"market_data_sync.{name} must not be called")


def _client(*, realign_service=None, market_data_sync=None, admin=True):
    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error(_request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content={"error": {"code": exc.code, "message": exc.message}})

    router = APIRouter()
    register_admin_maintenance_routes(
        router,
        realign_service=realign_service or _realign()[0],
        market_data_sync=market_data_sync or _NoSync(),
    )
    app.include_router(router, prefix="/api")
    if admin:
        app.dependency_overrides[require_admin] = lambda: ADMIN
    return TestClient(app), app


# --- require_admin -----------------------------------------------------------------


def _call_all(client):
    return [
        client.get(PREVIEW).status_code,
        client.post(APPLY, json={"asset_ids": [1]}).status_code,
        client.post(REBUILD).status_code,
        client.get(REBUILD).status_code,
    ]


def test_every_endpoint_requires_admin():
    service, repo, client_info, historical = _realign()
    sync_repo = FakeSyncRepo([VWCE])
    sync = _service(sync_repo)
    client, app = _client(realign_service=service, market_data_sync=sync, admin=False)

    def forbidden():
        raise AppError(code="forbidden", message="Admin access required", status_code=403)

    app.dependency_overrides[require_admin] = forbidden
    assert _call_all(client) == [403, 403, 403, 403]

    # Authenticated but not an admin (no ADMIN_USER_IDS / ADMIN_EMAILS match): the real require_admin.
    app.dependency_overrides.clear()
    app.dependency_overrides[require_auth] = lambda: AuthContext(user_id="someone", org_id=None, email="a@b.c", claims={})
    assert _call_all(client) == [403, 403, 403, 403]

    # Nothing read, written or started.
    assert repo.candidate_calls == [] and repo.update_calls == []
    assert client_info.calls == [] and historical.calls == []
    assert sync_repo.runs == []


def test_main_app_registers_the_admin_maintenance_endpoints():
    import app.main as api_main

    client = TestClient(api_main.app)
    # Dev user without ADMIN_*: 403 everywhere.
    assert _call_all(client) == [403, 403, 403, 403]
    assert isinstance(api_main.quote_currency_realign, QuoteCurrencyRealignService)
    paths = api_main.app.openapi().get("paths", {})
    assert {PREVIEW, APPLY, REBUILD} <= set(paths)
    assert set(paths[REBUILD]) == {"get", "post"}


# --- anteprima ------------------------------------------------------------------------


def test_preview_lists_changes_and_skipped_assets_without_writes():
    service, repo, info, historical = _realign()
    client, _ = _client(realign_service=service)

    response = client.get(PREVIEW)

    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "yfinance"
    assert body["candidates"] == 6
    assert body["changes"] == [
        {"asset_id": 1, "symbol": "AAPL", "provider_symbol": "AAPL", "stored": "EUR", "provider": "USD",
         "portfolio_count": 1},
        {"asset_id": 2, "symbol": "SE15", "provider_symbol": "SE15.L", "stored": "EUR", "provider": "GBX",
         "portfolio_count": 2},
    ]
    skipped = {s["asset_id"]: s for s in body["skipped"]}
    assert set(skipped) == {4, 5, 6}
    assert skipped[4]["reason"] == SKIP_PROVIDER_ERROR
    assert skipped[5]["reason"] == SKIP_NO_PROVIDER_SYMBOL
    assert skipped[6]["reason"].startswith("valuta del provider assente o non valida") and "N/A" in skipped[6]["reason"]
    # No provider call for the ISIN-only asset, the provider error does not stop the others.
    assert sorted(info.calls) == ["AAPL", "BAD.L", "NOPE.L", "SE15.L", "VWCE.MI"]
    # No secret from the provider error in the response.
    assert SECRET not in response.text
    # No writes, no FX download.
    assert repo.update_calls == [] and historical.calls == []
    assert repo.rows[1]["quote_currency"] == "EUR"
    assert repo.candidate_calls == [{"provider": "yfinance", "asset_ids": None, "limit": 0}]


def test_preview_same_currency_is_not_a_change():
    service, _, _, _ = _realign(rows=[_row(3, "VWCE.MI", "eur"), _row(7, "AAPL", "USD")])

    plan = service.preview()

    assert plan.candidates == 2 and plan.changes == [] and plan.skipped == []


def test_provider_errors_are_logged_without_the_message(caplog):
    service, _, _, _ = _realign(rows=[_row(4, "BAD.L", "EUR")])

    with caplog.at_level("WARNING"):
        plan = service.preview()

    assert [s.reason for s in plan.skipped] == [SKIP_PROVIDER_ERROR]
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


def test_plan_realignment_keeps_the_base_currencies():
    changes = plan_realignment([_row(2, "SE15", "EUR", bases=("gbp", "EUR", "EUR"))], {2: "GBp"})

    assert changes[0].base_currencies == ("EUR", "GBP")


# --- applicazione -----------------------------------------------------------------------


def test_apply_recomputes_the_plan_for_the_requested_ids_only():
    service, repo, info, historical = _realign()
    client, _ = _client(realign_service=service)

    # Currencies sent by the client are ignored: only the ids count.
    response = client.post(APPLY, json={"asset_ids": [2, 1, 3, 99, 1], "changes": [{"asset_id": 1, "provider": "JPY"}]})

    assert response.status_code == 200
    body = response.json()
    assert repo.candidate_calls[-1]["asset_ids"] == [1, 2, 3, 99]
    assert sorted(info.calls) == ["AAPL", "SE15.L", "VWCE.MI"]  # never the assets not requested
    assert body["requested"] == 4
    assert body["applied_count"] == 2
    assert [(c["asset_id"], c["stored"], c["provider"]) for c in body["applied"]] == [(1, "EUR", "USD"), (2, "EUR", "GBX")]
    assert body["not_applied"] == [
        {"asset_id": 3, "reason": NOT_APPLIED_NO_CHANGE},
        {"asset_id": 99, "reason": NOT_APPLIED_NO_CHANGE},
    ]
    assert body["portfolios_affected"] == 2
    assert repo.rows[1]["quote_currency"] == "USD" and repo.rows[2]["quote_currency"] == "GBX"
    # Assets outside the request untouched.
    assert repo.rows[4]["quote_currency"] == "EUR" and repo.rows[6]["quote_currency"] == "EUR "
    assert repo.update_calls == [[(1, "EUR", "USD"), (2, "EUR", "GBX")]]


def test_apply_skipped_assets_report_their_reason():
    service, repo, _, historical = _realign()

    result = service.apply([4, 5])

    assert result.applied == []
    assert result.not_applied == [
        {"asset_id": 4, "reason": SKIP_PROVIDER_ERROR},
        {"asset_id": 5, "reason": SKIP_NO_PROVIDER_SYMBOL},
    ]
    assert repo.update_calls == [] and historical.calls == []


def test_apply_is_conditional_on_the_stored_currency():
    service, repo, _, historical = _realign()
    repo.changed_meanwhile = {2: "GBP"}  # changed between the plan and the update

    result = service.apply([1, 2])

    assert [c.asset_id for c in result.applied] == [1]
    assert result.not_applied == [{"asset_id": 2, "reason": NOT_APPLIED_CHANGED}]
    assert repo.rows[2]["quote_currency"] == "GBP"
    # FX only for what was applied.
    assert historical.calls == [{"pairs": [("USD", "EUR")], "days": FX_HISTORY_DAYS}]


def test_apply_downloads_the_fx_history_of_the_series_currency():
    service, _, _, historical = _realign()
    client, _ = _client(realign_service=service)

    body = client.post(APPLY, json={"asset_ids": [1, 2]}).json()

    # GBX into EUR needs GBP/EUR; GBX into a GBP portfolio needs no pair.
    assert historical.calls == [{"pairs": [("GBP", "EUR"), ("USD", "EUR")], "days": 2000}]
    assert body["fx_days"] == 2000
    assert body["fx_pairs_requested"] == ["GBP/EUR", "USD/EUR"]
    assert body["fx_pairs_updated"] == ["GBP/EUR", "USD/EUR"]
    assert body["fx_pairs_failed"] == [] and body["fx_pairs_no_data"] == []


@pytest.mark.parametrize(
    ("currency", "bases", "expected"),
    [
        ("GBX", ("EUR",), [("GBP", "EUR")]),
        ("GBX", ("GBP",), []),
        ("GBX", ("EUR", "GBP"), [("GBP", "EUR")]),
        ("USD", ("EUR", "GBP"), [("USD", "EUR"), ("USD", "GBP")]),
        ("EUR", ("EUR",), []),
        ("ZAC", ("USD",), [("ZAR", "USD")]),
    ],
)
def test_fx_pairs_for_changes_go_through_fx_series_currency(currency, bases, expected):
    change = plan_realignment([_row(1, "X", "AAA", bases=bases)], {1: currency})

    assert fx_pairs_for_changes(change) == expected


def test_apply_reports_failed_fx_pairs_and_keeps_the_update():
    service, repo, _, _ = _realign(historical=FakeFxHistorical(fail={"GBP/EUR"}))

    result = service.apply([1, 2])

    assert len(result.applied) == 2
    assert result.fx.updated == ["USD/EUR"] and result.fx.failed == ["GBP/EUR"]

    crashing = FakeFxHistorical(raise_exc=RuntimeError(SECRET))
    service2, repo2, _, _ = _realign(historical=crashing)
    result2 = service2.apply([1])
    assert repo2.rows[1]["quote_currency"] == "USD"
    assert result2.fx.failed == ["USD/EUR"] and result2.fx.updated == []


def test_apply_without_changes_downloads_nothing():
    service, repo, _, historical = _realign()

    result = service.apply([3])

    assert result.applied == [] and result.fx.pairs == []
    assert repo.update_calls == [] and historical.calls == []


@pytest.mark.parametrize(
    "payload",
    [{"asset_ids": []}, {"asset_ids": list(range(1, 502))}, {"asset_ids": [0]}, {"asset_ids": [-3]},
     {"asset_ids": ["x"]}, {}],
)
def test_apply_rejects_invalid_bodies(payload):
    service, repo, info, _ = _realign()
    client, _ = _client(realign_service=service)

    assert client.post(APPLY, json=payload).status_code == 422
    assert repo.candidate_calls == [] and info.calls == []


def test_apply_accepts_the_maximum_number_of_ids():
    service, repo, _, _ = _realign()
    client, _ = _client(realign_service=service)

    response = client.post(APPLY, json={"asset_ids": list(range(1, 501))})

    assert response.status_code == 200
    assert len(repo.candidate_calls[-1]["asset_ids"]) == 500


# --- ricostruzione dello storico ----------------------------------------------------------

SPY = PricingAsset(asset_id=10, symbol="SPY", provider_symbol="SPY", market_symbol="SPY")


class BenchmarkSyncRepo(FakeSyncRepo):
    """FakeSyncRepo plus the benchmark lookups (assets created by GET /benchmarks)."""

    def __init__(self, *args, benchmarks=None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.benchmarks = dict(benchmarks or {"SPY": 10, "QQQ": 11})

    def get_asset_by_symbol(self, symbol):
        asset_id = self.benchmarks.get(symbol)
        return {"id": asset_id, "symbol": symbol, "name": symbol} if asset_id else None

    def get_asset_pricing_symbol(self, asset_id, provider):
        symbol = next(s for s, aid in self.benchmarks.items() if aid == asset_id)
        return PricingAsset(asset_id=asset_id, symbol=symbol, provider_symbol=symbol)


def _sync_repo(assets=(VWCE, AAPL), latest=None):
    clock = Clock(TUESDAY_NIGHT)
    repo = BenchmarkSyncRepo(
        list(assets),
        latest=latest if latest is not None else {1: (date(2026, 11, 2), 99.0), 2: (date(2026, 11, 2), 99.0)},
        fx_pairs=[("USD", "EUR")],
        clock=clock,
    )
    return repo


def test_rebuild_starts_a_forced_lookback_run_for_bars_and_fx():
    repo = _sync_repo()
    historical = FakeHistorical(repo, bars={"VWCE.MI": date(2026, 11, 3), "AAPL": date(2026, 11, 3), "QQQ": date(2026, 11, 3)})
    sync = _service(repo, historical=historical)
    client, _ = _client(market_data_sync=sync)

    response = client.post(REBUILD)

    assert response.status_code == 202
    assert response.json() == {"run_id": 1, "status": "running", "lookback_days": 2000}
    run = repo.runs[0]
    assert run["trigger"] == "admin_rebuild" and run["status"] == "success"
    # Forced window on bars and FX, far above market_data_sync_max_lookback_days (30).
    assert historical.bar_calls[0] == {"days": 2000, "now": TUESDAY_NIGHT, "symbols": ["VWCE.MI", "AAPL"]}
    assert historical.fx_calls == [{"pairs": [("USD", "EUR"), ], "days": 2000}]
    steps = {s["name"]: s for s in run["steps"]}
    assert list(steps) == ["quotes", "bars", "fx", "benchmarks"]
    assert steps["bars"]["lookback_days"] == 2000
    assert steps["benchmarks"]["blocking"] is False and steps["benchmarks"]["lookback_days"] == 2000
    # Benchmarks not held in a portfolio, same window.
    assert historical.bar_calls[1] == {"days": 2000, "now": TUESDAY_NIGHT, "symbols": ["SPY", "QQQ"]}
    assert steps["benchmarks"]["requested"] == 2 and steps["benchmarks"]["updated"] == 1


def test_rebuild_window_follows_the_days_parameter_and_skips_held_benchmarks():
    repo = _sync_repo(assets=(VWCE, SPY), latest={1: (date(2026, 11, 2), 1.0), 10: (date(2026, 11, 2), 1.0)})
    historical = FakeHistorical(repo)
    client, _ = _client(market_data_sync=_service(repo, historical=historical))

    response = client.post(f"{REBUILD}?days=365")

    assert response.status_code == 202 and response.json()["lookback_days"] == 365
    assert [c["days"] for c in historical.bar_calls] == [365, 365]
    assert historical.fx_calls[0]["days"] == 365
    # SPY is held: refreshed by the bars step, not again by the benchmarks step.
    assert historical.bar_calls[0]["symbols"] == ["VWCE.MI", "SPY"]
    assert historical.bar_calls[1]["symbols"] == ["QQQ"]


@pytest.mark.parametrize("days", [29, 2001, 0, -5])
def test_rebuild_rejects_days_out_of_range(days):
    repo = _sync_repo()
    client, _ = _client(market_data_sync=_service(repo))

    assert client.post(f"{REBUILD}?days={days}").status_code == 422
    assert repo.runs == []


def test_rebuild_answers_409_with_the_run_id_when_a_sync_is_running():
    repo = _sync_repo()
    lock = SharedAdvisoryLock()
    client, _ = _client(market_data_sync=_service(repo, lock=lock))
    repo.create_market_data_sync_run("external")  # another process is syncing
    lock.held = True

    response = client.post(REBUILD)

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "already_running" and body["run_id"] == 1
    assert body["error"]["code"] == "already_running"
    assert body["error"]["message"] == "Sincronizzazione dei dati di mercato già in corso"
    assert body["error"]["details"] == {"run_id": 1}
    assert len(repo.runs) == 1


def test_rebuild_status_returns_the_sync_status_payload():
    repo = _sync_repo()
    sync = _service(repo, historical=FakeHistorical(repo, bars={"VWCE.MI": date(2026, 11, 3)}))
    client, _ = _client(market_data_sync=sync)
    client.post(REBUILD)

    body = client.get(REBUILD).json()

    assert body["running"] is None
    assert body["last_run"]["trigger"] == "admin_rebuild"
    assert body["last_run"]["status"] == "partial"  # AAPL has no bar of the last session
    assert body["last_run"]["assets_requested"] == 2
    assert [s["name"] for s in body["last_run"]["steps"]] == ["quotes", "bars", "fx", "benchmarks"]
    assert [row["symbol"] for row in body["lagging"]] == ["AAPL"]


def test_normal_sync_keeps_the_capped_lookback_and_no_benchmarks_step():
    # Bars older than the cap: the window stops at market_data_sync_max_lookback_days.
    old_bars = {1: (date(2025, 1, 2), 1.0), 2: (date(2025, 1, 2), 1.0)}
    repo = _sync_repo(latest=dict(old_bars))
    historical = FakeHistorical(repo, bars={"VWCE.MI": date(2026, 11, 3), "AAPL": date(2026, 11, 3)})
    sync = _service(repo, historical=historical)

    sync.run_sync("admin_rebuild", lookback_days=2000)
    repo.latest = dict(old_bars)  # as if the provider had nothing newer
    outcome = sync.run_sync("external")

    assert [c["days"] for c in historical.bar_calls] == [2000, 2000, 30]  # rebuild bars + benchmarks, then capped
    assert [c["days"] for c in historical.fx_calls] == [2000, 30]
    assert [s["name"] for s in outcome.steps] == ["quotes", "bars", "fx"]
    assert repo.runs[1]["trigger"] == "external"


@pytest.mark.parametrize("days", [29, 2001, True, 30.5])
def test_try_begin_rejects_a_forced_lookback_out_of_range(days):
    repo = _sync_repo()
    lock = SharedAdvisoryLock()
    sync = _service(repo, lock=lock)

    with pytest.raises(ValueError):
        sync.try_begin("admin_rebuild", lookback_days=days)
    assert repo.runs == [] and not lock.held
    # Locks left free: a valid run still starts.
    assert isinstance(sync.start_in_background("admin_rebuild", lookback_days=30), mds.SyncStarted)


def test_forced_lookback_bounds():
    assert mds.validate_forced_lookback(None) is None
    assert mds.validate_forced_lookback(30) == 30
    assert mds.validate_forced_lookback(2000) == 2000
    assert "admin_rebuild" in mds.VALID_TRIGGERS


# --- migrazione ------------------------------------------------------------------------------


def test_admin_rebuild_trigger_migration():
    db = (REPO_ROOT / "database" / "migrations" / "20261212_01_market_data_sync_admin_rebuild.sql").read_text(encoding="utf-8")
    app_copy = Path(__file__).resolve().parents[2] / "app" / "sql" / "migrations" / "add_market_data_sync_admin_rebuild.sql"
    assert app_copy.read_text(encoding="utf-8") == db
    assert "'admin_rebuild'" in db and "market_data_sync_runs_trigger_check" in db
    assert "if not exists" in db  # recreated only when needed
    schema = (REPO_ROOT / "database" / "schema.sql").read_text(encoding="utf-8")
    assert "'scheduler', 'manual', 'admin_rebuild')" in schema


def test_startup_migrations_include_the_admin_rebuild_trigger(monkeypatch):
    import app.db as db
    import app.main as api_main

    executed = []

    class _Conn:
        def execute(self, statement, *args):
            executed.append(str(statement))

    class _Begin:
        def __enter__(self):
            return _Conn()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(db, "engine", SimpleNamespace(begin=lambda: _Begin()))
    api_main._apply_pending_migrations()
    create = next(i for i, sql in enumerate(executed) if "create table if not exists market_data_sync_runs" in sql)
    alter = next(i for i, sql in enumerate(executed) if "'admin_rebuild'" in sql)
    assert create < alter


# --- repository (SQL) -------------------------------------------------------------------------


class _ScriptedConn:
    def __init__(self, rows=(), rowcounts=None) -> None:
        self.rows = list(rows)
        self.rowcounts = dict(rowcounts or {})
        self.statements: list[tuple[str, dict]] = []

    def execute(self, statement, params=None):
        self.statements.append((str(statement), dict(params or {})))
        rows = self.rows
        rowcount = self.rowcounts.get((params or {}).get("asset_id"), 0)

        class _Result:
            def mappings(self):
                return self

            def all(self):
                return rows

        result = _Result()
        result.rowcount = rowcount
        return result


def _quote_repo(conn):
    from app.repository._quote_currency import QuoteCurrencyMixin

    class _Begin:
        def __enter__(self):
            return conn

        def __exit__(self, *exc):
            return False

    class _Repo(QuoteCurrencyMixin):
        engine = SimpleNamespace(begin=lambda: _Begin())

    return _Repo()


def test_candidates_query_filters_ids_and_reads_the_base_currencies():
    conn = _ScriptedConn(rows=[{
        "id": 2, "symbol": "SE15", "quote_currency": "EUR", "provider_symbol": "SE15.L",
        "portfolio_ids": [1, 2], "base_currencies": ["EUR", "GBP"],
    }])
    repo = _quote_repo(conn)

    rows = repo.get_quote_currency_candidates(" YFinance ", asset_ids=[2, 1, 2], limit=10)

    assert rows == [{
        "id": 2, "symbol": "SE15", "quote_currency": "EUR", "provider_symbol": "SE15.L",
        "portfolio_ids": [1, 2], "base_currencies": ["EUR", "GBP"],
    }]
    sql, params = conn.statements[0]
    assert params == {"provider": "yfinance", "asset_ids": [1, 2], "limit": 10}
    assert "a.id = any(:asset_ids)" in sql and "limit :limit" in sql
    assert "join portfolios p on p.id = u.portfolio_id" in sql
    assert "portfolio_target_allocations" in sql

    # No filter and no limit: every candidate; an empty id list makes no query.
    repo.get_quote_currency_candidates("yfinance")
    assert conn.statements[1][1] == {"provider": "yfinance"}
    assert "any(:asset_ids)" not in conn.statements[1][0]
    assert repo.get_quote_currency_candidates("yfinance", asset_ids=[]) == []
    assert len(conn.statements) == 2


def test_conditional_update_returns_only_the_updated_ids():
    conn = _ScriptedConn(rowcounts={1: 1, 2: 0})
    repo = _quote_repo(conn)

    applied = repo.apply_quote_currency_changes([(1, "eur", "usd"), (2, "EUR", "GBX")])

    assert applied == [1]
    sql, params = conn.statements[0]
    assert "upper(trim(quote_currency)) = :old_ccy" in sql
    assert params == {"new_ccy": "USD", "asset_id": 1, "old_ccy": "EUR"}
    assert repo.apply_quote_currency_changes([]) == []


# --- scripts/realign_quote_currency.py: CLI sottile sul servizio --------------------------------


def _load_script(monkeypatch):
    import importlib.util
    import sys

    path = REPO_ROOT / "scripts" / "realign_quote_currency.py"
    spec = importlib.util.spec_from_file_location("realign_quote_currency_cli", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)  # removed after the test
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("apply", [False, True])
def test_script_runs_the_service(monkeypatch, capsys, apply):
    import app.finance_client as finance_client
    import app.repository as repository
    import app.services.historical_service as historical_module

    script = _load_script(monkeypatch)
    repo = FakeRealignRepo(_rows())
    historical = FakeFxHistorical()
    monkeypatch.setattr(repository, "PortfolioRepository", lambda engine: repo)
    monkeypatch.setattr(historical_module, "HistoricalIngestionService", lambda settings, r: historical)
    monkeypatch.setattr(finance_client, "make_finance_client", lambda settings: FakeInfoClient(PROVIDER_CURRENCIES))
    monkeypatch.setattr("sys.argv", ["realign_quote_currency.py", *(["--apply"] if apply else [])])

    assert script.main() == 0

    out = capsys.readouterr().out
    assert "[PLAN] asset_id=1 symbol=AAPL provider_symbol=AAPL quote_currency: EUR -> USD portafogli=1" in out
    assert "[SKIP] asset_id=5" in out and SECRET not in out
    if not apply:
        assert "DRY-RUN" in out
        assert repo.update_calls == [] and historical.calls == []
    else:
        assert "Done (APPLY). aggiornati=2 portafogli_coinvolti=2" in out
        assert repo.rows[1]["quote_currency"] == "USD" and repo.rows[2]["quote_currency"] == "GBX"
        assert historical.calls == [{"pairs": [("GBP", "EUR"), ("USD", "EUR")], "days": 2000}]
        assert "backfill-daily?portfolio_id=1&days=2000&asset_scope=all" in out
