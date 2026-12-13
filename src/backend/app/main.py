
import json
import logging
import math
import os
import warnings
from contextlib import asynccontextmanager
from typing import Any

import anyio.to_thread

from fastapi import Depends, FastAPI, Request, APIRouter
from sqlalchemy import text
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware


class _SafeEncoder(json.JSONEncoder):
    """JSON encoder that converts NaN/Inf to None instead of raising."""
    def default(self, o: Any) -> Any:
        return super().default(o)

    def iterencode(self, o: Any, _one_shot: bool = False) -> Any:
        return super().iterencode(self._sanitize(o), _one_shot=_one_shot)

    @staticmethod
    def _sanitize(obj: Any) -> Any:
        if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
            return None
        if isinstance(obj, dict):
            return {k: _SafeEncoder._sanitize(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_SafeEncoder._sanitize(v) for v in obj]
        return obj


class SafeJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return json.dumps(
            content,
            ensure_ascii=False,
            allow_nan=False,
            cls=_SafeEncoder,
        ).encode("utf-8")


from .auth import AuthContext, require_admin
from .middleware import RequestLoggingMiddleware
from .config import get_settings
from .crypto import CryptoConfigError, init_field_crypto
from .version import APP_VERSION
from .db import engine
from .errors import AppError
from .finance_client import make_finance_client
from .models import AdminUsageSummary, ErrorResponse
from .repository import PortfolioRepository
from .scheduler import PriceRefreshScheduler
from .services.csv_service import CsvImportService
from .services.field_encryption_backfill import FieldEncryptionBackfillRunner
from .services.historical_service import HistoricalIngestionService
from .services.market_data_sync import MarketDataSyncService, launch_startup_catch_up
from .services.pac_service import PacExecutionService
from .services.performance_service import PerformanceService
from .services.pricing_service import PriceIngestionService
from .services.quote_currency_realign import QuoteCurrencyRealignService
from .justetf_client import JustEtfClient
from .services.doctor_policy.service import get_doctor_policy_service
from .services.auditor.store import AuditorNightlyService, launch_interrupted_check

# --- Route registrations ---
from .api.instant_portfolio_analyzer import register_instant_portfolio_analyzer_routes
from .api.routes_aggregate import register_aggregate_routes
from .api.routes_doctor import register_doctor_routes
from .api.routes_tribunal import register_tribunal_routes
from .api.portfolio_health import register_portfolio_health_routes
from .api.routes_portfolio import register_portfolio_routes
from .api.routes_assets import register_assets_routes
from .api.routes_transactions import register_transactions_routes
from .api.routes_pricing import register_pricing_routes
from .api.routes_analytics import register_analytics_routes
from .api.routes_rebalancing import register_rebalancing_routes
from .api.routes_markets import register_markets_routes
from .api.routes_cash import register_cash_routes
from .api.routes_csv import register_csv_routes
from .api.routes_pac import register_pac_routes
from .api.routes_copilot import register_copilot_routes
from .api.routes_internal import register_internal_routes
from .api.routes_admin_maintenance import register_admin_maintenance_routes
from .api.routes_auditor_internal import register_auditor_internal_routes
from .api.routes_auditor_user import register_auditor_user_routes
from .mcp_server import register_mcp_routes

# ---------------------------------------------------------------------------
# Service initialization
# ---------------------------------------------------------------------------

settings = get_settings()
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# httpx logs every request URL at INFO, query string included: that would put
# API keys passed as parameters (FMP) in the logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
# yfinance still passes inplace=True to pandas, which pandas 3 deprecates: one
# warning per downloaded series floods the logs with nothing to act on here.
# Importing yfinance re-enables its own deprecation warnings, so it is imported
# first and this filter goes ahead of its own.
import yfinance  # noqa: E402

warnings.filterwarnings("ignore", message="The inplace keyword", module="yfinance")

# yfinance creates its cache folder (ticker timezones, Yahoo cookie) on first
# use without tolerating a concurrent creation: two request threads racing on
# it make yfinance drop both caches for the life of the process ("Failed to
# create TzCache ... File exists"), which means more requests to Yahoo.
# Create the folder before any request runs.
_yfinance_cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "py-yfinance")
try:
    os.makedirs(_yfinance_cache_dir, exist_ok=True)
    yfinance.set_tz_cache_location(_yfinance_cache_dir)
except OSError as exc:
    logging.getLogger(__name__).warning("yfinance cache folder unavailable (%s): %s", _yfinance_cache_dir, exc)

repo = PortfolioRepository(engine)
pricing_service = PriceIngestionService(settings, repo)
historical_service = HistoricalIngestionService(settings, repo)
csv_import_service = CsvImportService(repo)
pac_service = PacExecutionService(engine)
performance_service = PerformanceService(repo)
# TASK-54: one sync service for every trigger (startup catch-up, GitHub
# Actions via /api/internal/market-data/sync, the scheduler's daily job).
market_data_sync = MarketDataSyncService(settings, repo, pricing_service, historical_service)
scheduler = PriceRefreshScheduler(
    settings, pricing_service, pac_service, historical_service, repo, market_data_sync=market_data_sync,
)
# TASK-41 / TASK-100: riallineamento di assets.quote_currency dall'area Admin.
quote_currency_realign = QuoteCurrencyRealignService(settings, repo, historical_service)
# TASK-57: background backfill of the field encryption at startup.
field_encryption_backfill = FieldEncryptionBackfillRunner(engine)
# TASK-80: nightly Auditor run (POST /api/internal/auditor/run from GitHub Actions):
# offline provider, background thread, results only (docs/auditor/architecture.md §6.1, §7.2).
auditor_nightly = AuditorNightlyService(settings, engine)
finance_client = make_finance_client(settings)
justetf_client = JustEtfClient(settings=settings)


class RuntimeDependencyProxy:
    """Resolve app-level singletons lazily so tests can monkeypatch them after startup."""

    def __init__(self, getter):
        self._getter = getter

    def __getattr__(self, name: str) -> Any:
        return getattr(self._getter(), name)


# Shared with the Copilot tools (one evaluation cache per process).
doctor_policy_service = get_doctor_policy_service(RuntimeDependencyProxy(lambda: repo))


# ---------------------------------------------------------------------------
# Feature flag helper
# ---------------------------------------------------------------------------

def ensure_target_allocation_enabled() -> None:
    """Feature-flag guard for code paths exclusively tied to Target Allocation."""
    if not settings.enable_target_allocation:
        raise AppError(
            code="feature_disabled",
            message="Feature Target Allocation disabilitata",
            status_code=404,
        )


# ---------------------------------------------------------------------------
# Migrations
# ---------------------------------------------------------------------------

def _apply_pending_migrations():
    """Apply new SQL migrations that haven't been applied yet (idempotent)."""
    from .db import engine as _engine
    try:
        with _engine.begin() as conn:
            from .sql import load_sql
            conn.execute(text(load_sql("migrations/create_asset_metadata")))
            conn.execute(text(load_sql("migrations/create_etf_enrichment")))
            conn.execute(text(load_sql("migrations/add_fire_expected_return_pct")))
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS idx_etf_enrichment_isin ON etf_enrichment(isin)
            """))
        logging.getLogger(__name__).info("asset_metadata, etf_enrichment and fire settings migrations ensured")
    except Exception as exc:
        logging.getLogger(__name__).warning("Migration check failed: %s", exc)
    # Separate transaction: a failure here must not roll back the ones above.
    try:
        with _engine.begin() as conn:
            from .sql import load_sql
            conn.execute(text(load_sql("migrations/create_market_data_sync")))
        logging.getLogger(__name__).info("market data sync tables ensured")
    except Exception as exc:
        logging.getLogger(__name__).warning("Market data sync migration check failed: %s", exc)
    # 'admin_rebuild' trigger (Admin history rebuild, TASK-100): after the table
    # exists, own transaction; the constraint is recreated only when needed.
    try:
        with _engine.begin() as conn:
            from .sql import load_sql
            conn.execute(text(load_sql("migrations/add_market_data_sync_admin_rebuild")))
        logging.getLogger(__name__).info("market data sync admin_rebuild trigger ensured")
    except Exception as exc:
        logging.getLogger(__name__).warning("Market data sync admin_rebuild migration check failed: %s", exc)
    # Portfolio Doctor 2.0 policies: own transaction, like the one above.
    try:
        with _engine.begin() as conn:
            from .sql import load_sql
            conn.execute(text(load_sql("migrations/create_doctor_policies")))
        logging.getLogger(__name__).info("doctor policy tables ensured")
    except Exception as exc:
        logging.getLogger(__name__).warning("Doctor policy migration check failed: %s", exc)
    # Tribunale (TASK-66): last saved session and daily usage, own transaction.
    try:
        with _engine.begin() as conn:
            from .sql import load_sql
            conn.execute(text(load_sql("migrations/create_tribunal_sessions")))
        logging.getLogger(__name__).info("tribunal session tables ensured")
    except Exception as exc:
        logging.getLogger(__name__).warning("Tribunal session migration check failed: %s", exc)
    # Auditor (TASK-80): nightly run history, own transaction.
    try:
        with _engine.begin() as conn:
            from .sql import load_sql
            conn.execute(text(load_sql("migrations/create_auditor")))
        logging.getLogger(__name__).info("auditor tables ensured")
    except Exception as exc:
        logging.getLogger(__name__).warning("Auditor migration check failed: %s", exc)
    # price_bars_1d.adj_close: batch_upsert_price_bars_1d always writes it, so
    # every price upsert would fail without it. Own transaction.
    try:
        with _engine.begin() as conn:
            from .sql import load_sql
            conn.execute(text(load_sql("migrations/add_price_bars_adj_close")))
        logging.getLogger(__name__).info("price_bars_1d.adj_close ensured")
    except Exception as exc:
        logging.getLogger(__name__).warning("price_bars_1d.adj_close migration check failed: %s", exc)


# ---------------------------------------------------------------------------
# App lifecycle
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.app_env != "dev" and not settings.clerk_auth_enabled:
        raise RuntimeError("Refusing to start with Clerk auth disabled outside dev")
    # TASK-57: fails in production without DATA_ENCRYPTION_KEYS / DATA_BLIND_INDEX_KEY.
    try:
        field_crypto = init_field_crypto(settings)
    except CryptoConfigError as exc:
        raise RuntimeError(f"Refusing to start: {exc}") from exc
    # Keep the sync-handler threadpool no wider than the connection pool, so a burst
    # queues for a thread instead of piling up on db_pool_timeout and failing.
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.request_threadpool_size
    _apply_pending_migrations()
    scheduler.start()
    # Non-blocking: needs_sync() and the sync itself run in a daemon thread.
    launch_startup_catch_up(market_data_sync, settings)
    # TASK-57: encrypts the remaining plaintext in a daemon thread (advisory
    # lock, never raises); a no-op without keys or with DATA_BACKFILL_ON_STARTUP=false.
    field_encryption_backfill.start(field_crypto, settings)
    # TASK-80: a nightly Auditor run left 'running' by a dead process becomes
    # 'interrupted' (daemon thread, only when the run lock is free).
    launch_interrupted_check(auditor_nightly)
    try:
        yield
    finally:
        # Stops after the current batch; the next startup resumes (idempotent).
        field_encryption_backfill.stop(timeout=5.0)
        scheduler.shutdown()


def api_docs_kwargs(app_settings) -> dict[str, Any]:
    """FastAPI(...) arguments that turn off /docs, /redoc and /openapi.json
    when API_DOCS_ENABLED resolves to false (default in production)."""
    if app_settings.api_docs_enabled_resolved:
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


app = FastAPI(
    title="Valore365 API",
    version=APP_VERSION,
    lifespan=lifespan,
    default_response_class=SafeJSONResponse,
    **api_docs_kwargs(settings),
)

# --- Middleware stack (added in reverse order: last added = first executed) ---

# CORS
if settings.app_env == "dev":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
else:
    _cors_kwargs: dict[str, Any] = dict(
        allow_origins=settings.cors_allowed_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )
    if settings.cors_allowed_origin_regex:
        _cors_kwargs["allow_origin_regex"] = settings.cors_allowed_origin_regex
    app.add_middleware(CORSMiddleware, **_cors_kwargs)

# Request logging (runs after CORS)
app.add_middleware(RequestLoggingMiddleware)


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------

@app.exception_handler(AppError)
async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"error": {"code": "validation_error", "message": str(exc)}})


# ---------------------------------------------------------------------------
# Router + route registration
# ---------------------------------------------------------------------------

router = APIRouter()

# Core endpoints that stay in main
@router.get("/health")
def health() -> dict[str, Any]:
    """Liveness + readiness: pings DB to verify connectivity."""
    db_ok = True
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    status = "ok" if db_ok else "degraded"
    return {"status": status, "db": "ok" if db_ok else "unreachable"}


@router.get("/admin/usage-summary", response_model=AdminUsageSummary, responses={403: {"model": ErrorResponse}})
def get_admin_usage_summary(_auth: AuthContext = Depends(require_admin)) -> AdminUsageSummary:
    return repo.get_admin_usage_summary()


@router.get("/admin/field-encryption/backfill", responses={403: {"model": ErrorResponse}})
def get_field_encryption_backfill_status(_auth: AuthContext = Depends(require_admin)) -> dict[str, Any]:
    """Last startup backfill run of THIS process (TASK-57, docs/field-encryption.md)."""
    return field_encryption_backfill.status()


# Register all route modules.
# Aggregate routes (/portfolios/aggregate/...) go first: routes match in
# registration order, so they must precede every /portfolios/{portfolio_id}/...
register_aggregate_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    performance_service=RuntimeDependencyProxy(lambda: performance_service),
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
    justetf_client=RuntimeDependencyProxy(lambda: justetf_client),
    ensure_target_allocation_enabled=ensure_target_allocation_enabled,
)
# Portfolio Doctor 2.0 (/doctor/...): before the portfolio health routes.
register_doctor_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    settings=settings,
    service_getter=lambda: doctor_policy_service,
)
# Tribunale del portafoglio (/doctor/tribunal/...): after the Doctor routes.
register_tribunal_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    settings=settings,
    service_getter=lambda: doctor_policy_service,
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
    justetf_client=RuntimeDependencyProxy(lambda: justetf_client),
)
register_instant_portfolio_analyzer_routes(router, repo, csv_import_service=csv_import_service)
register_portfolio_health_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    RuntimeDependencyProxy(lambda: finance_client),
    justetf_client=RuntimeDependencyProxy(lambda: justetf_client),
)
register_portfolio_routes(router, RuntimeDependencyProxy(lambda: repo), settings=settings)
register_assets_routes(
    router, RuntimeDependencyProxy(lambda: repo),
    settings=settings,
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
    justetf_client=RuntimeDependencyProxy(lambda: justetf_client),
    historical_service=RuntimeDependencyProxy(lambda: historical_service),
    ensure_target_allocation_enabled=ensure_target_allocation_enabled,
)
register_transactions_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    historical_service=RuntimeDependencyProxy(lambda: historical_service),
)
register_pricing_routes(
    router, RuntimeDependencyProxy(lambda: repo),
    settings=settings,
    pricing_service=RuntimeDependencyProxy(lambda: pricing_service),
    historical_service=RuntimeDependencyProxy(lambda: historical_service),
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
    ensure_target_allocation_enabled=ensure_target_allocation_enabled,
)
register_analytics_routes(
    router, RuntimeDependencyProxy(lambda: repo),
    performance_service=RuntimeDependencyProxy(lambda: performance_service),
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
)
register_rebalancing_routes(
    router, RuntimeDependencyProxy(lambda: repo),
    settings=settings,
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
    historical_service=RuntimeDependencyProxy(lambda: historical_service),
    ensure_target_allocation_enabled=ensure_target_allocation_enabled,
)
register_markets_routes(router, RuntimeDependencyProxy(lambda: repo), finance_client=RuntimeDependencyProxy(lambda: finance_client))
register_cash_routes(router, RuntimeDependencyProxy(lambda: repo))
register_csv_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    settings=settings,
    csv_import_service=RuntimeDependencyProxy(lambda: csv_import_service),
)
register_pac_routes(router, RuntimeDependencyProxy(lambda: repo), engine=engine)
register_copilot_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    settings=settings,
    performance_service=RuntimeDependencyProxy(lambda: performance_service),
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
    justetf_client=RuntimeDependencyProxy(lambda: justetf_client),
)

register_internal_routes(
    router,
    settings=settings,
    market_data_sync=RuntimeDependencyProxy(lambda: market_data_sync),
    # TASK-100: la manutenzione della valuta di quotazione anche con il token (workflow GitHub).
    realign_service=RuntimeDependencyProxy(lambda: quote_currency_realign),
)
register_auditor_internal_routes(
    router,
    settings=settings,
    service=RuntimeDependencyProxy(lambda: auditor_nightly),
)
# TASK-41 / TASK-100: manutenzione dei dati di mercato (require_admin).
register_admin_maintenance_routes(
    router,
    realign_service=RuntimeDependencyProxy(lambda: quote_currency_realign),
    market_data_sync=RuntimeDependencyProxy(lambda: market_data_sync),
)
# TASK-81: controlli notturni dei propri portafogli, in sola lettura (Doctor).
register_auditor_user_routes(
    router,
    RuntimeDependencyProxy(lambda: repo),
    store_getter=lambda: auditor_nightly.store,
)

app.include_router(router, prefix="/api")

# Remote MCP server (read-only, Clerk OAuth). Served at /mcp, outside /api:
# it authenticates every request itself and never uses the dev-user fallback.
register_mcp_routes(
    app,
    settings,
    repo=RuntimeDependencyProxy(lambda: repo),
    performance_service=RuntimeDependencyProxy(lambda: performance_service),
    finance_client=RuntimeDependencyProxy(lambda: finance_client),
    # No justetf_client: MCP is strictly read-only (X-Ray would write
    # the shared etf_enrichment cache).
)
