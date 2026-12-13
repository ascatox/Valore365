"""Internal endpoints of the market data sync (TASK-54), for the GitHub Actions cron.

POST /api/internal/market-data/sync[?force=true][?lookback_days=N]
    202 {run_id, status: 'running'}: sync started in a background thread;
    409 {code: 'already_running', run_id}: another sync holds the lock;
    200 {status: 'up_to_date', last_successful_price_sync}: nothing to do
    (needs_sync() false and no force).
    lookback_days (30..2000, else 422): history rebuild (TASK-100), the same
    run as POST /api/admin/market-data/rebuild-history: trigger 'admin_rebuild',
    forced window for bars and FX, needs_sync()/force ignored;
    202 {run_id, status: 'running', lookback_days}.
GET /api/internal/market-data/sync/status
    last run, running run, last success and the lagging assets (counts and
    symbols only, never user data).
GET /api/internal/maintenance/quote-currency
    TASK-100, quote currency preview (no writes): the same JSON as
    GET /api/admin/assets/quote-currency.
POST /api/internal/maintenance/quote-currency/apply   body {asset_ids: [int]} (1..500)
    The same JSON as POST /api/admin/assets/quote-currency/apply: the plan is
    recomputed server side for those ids, then 2000 days of FX for the new pairs.
    For the "Market Data Maintenance" workflow (operator without an admin session).

Auth: ``Authorization: Bearer <MARKET_DATA_SYNC_TOKEN>``, compared in
constant time. Token unset -> 404 (endpoints disabled). Rate limits per
caller IP: POST market_data_sync_rate_limit_requests per window, status
market_data_sync_status_rate_limit_requests, failed auth
market_data_sync_auth_failure_limit_requests (a valid token is never
blocked by others' failures). The maintenance endpoints share the POST budget
(they call the provider for every candidate asset). lookback_days and the
apply body are validated only after the token check, so a disabled endpoint
answers 404 to them too. Excluded from the OpenAPI schema.
"""

from __future__ import annotations

import hmac
import logging
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from ..models import AdminQuoteCurrencyApplyRequest
from ..rate_limit import SlidingWindowRateLimiter, client_ip
from ..services.market_data_sync import FORCED_LOOKBACK_MAX_DAYS, FORCED_LOOKBACK_MIN_DAYS, AlreadyRunning
from .routes_admin_maintenance import REBUILD_TRIGGER, quote_currency_apply_payload, quote_currency_preview_payload

logger = logging.getLogger(__name__)

SYNC_PATH = "/internal/market-data/sync"
STATUS_PATH = "/internal/market-data/sync/status"
QUOTE_CURRENCY_PATH = "/internal/maintenance/quote-currency"
QUOTE_CURRENCY_APPLY_PATH = "/internal/maintenance/quote-currency/apply"


def _error(status_code: int, code: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}, **extra})


def _already_running(run_id: int | None) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={
            "code": "already_running",
            "run_id": run_id,
            "error": {"code": "already_running", "message": "Sincronizzazione già in corso"},
        },
    )


def parse_lookback_days(raw: str | None) -> int | None:
    """None when absent; the days as an int when within the forced window bounds; ValueError otherwise."""
    if raw is None:
        return None
    text = raw.strip()
    if not (text.isascii() and text.isdigit()):
        raise ValueError("lookback_days non numerico")
    value = int(text)
    if not FORCED_LOOKBACK_MIN_DAYS <= value <= FORCED_LOOKBACK_MAX_DAYS:
        raise ValueError("lookback_days fuori intervallo")
    return value


class InternalSyncGuard:
    """Token check and rate limits of the internal endpoints (one per app)."""

    def __init__(self, settings) -> None:
        self.settings = settings
        window = int(getattr(settings, "market_data_sync_rate_limit_window_seconds", 3600))
        self.sync_limiter = SlidingWindowRateLimiter(
            max_requests=int(getattr(settings, "market_data_sync_rate_limit_requests", 10)), window_seconds=window,
        )
        self.status_limiter = SlidingWindowRateLimiter(
            max_requests=int(getattr(settings, "market_data_sync_status_rate_limit_requests", 240)),
            window_seconds=window,
        )
        self.auth_failures = SlidingWindowRateLimiter(
            max_requests=int(getattr(settings, "market_data_sync_auth_failure_limit_requests", 30)),
            window_seconds=window,
        )

    def check(self, request: Request, limiter: SlidingWindowRateLimiter) -> JSONResponse | None:
        """None when the request may proceed, else the error response."""
        expected = str(getattr(self.settings, "market_data_sync_token", "") or "").strip()
        if not expected:
            return _error(404, "not_found", "Not Found")
        ip = client_ip(request, self.settings)
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        valid = scheme.lower() == "bearer" and hmac.compare_digest(
            token.strip().encode("utf-8"), expected.encode("utf-8"),
        )
        if not valid:
            if not self.auth_failures.allow(f"auth:{ip}"):
                return _error(429, "rate_limited", "Too many requests. Please slow down.")
            logger.warning("market_data_sync internal endpoint: invalid token ip=%s path=%s", ip, request.url.path)
            return JSONResponse(
                status_code=401,
                content={"error": {"code": "unauthorized", "message": "Token non valido"}},
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not limiter.allow(f"ok:{ip}"):
            retry_after = max(1, limiter.retry_after(f"ok:{ip}"))
            return JSONResponse(
                status_code=429,
                content={"error": {"code": "rate_limited", "message": "Too many requests. Please slow down."}},
                headers={"Retry-After": str(retry_after)},
            )
        return None


def register_internal_routes(
    router: APIRouter, *, settings, market_data_sync, realign_service=None,
) -> InternalSyncGuard:
    """Sync endpoints; with ``realign_service`` also the quote currency maintenance (TASK-100)."""
    guard = InternalSyncGuard(settings)

    @router.post(SYNC_PATH, include_in_schema=False)
    def trigger_market_data_sync(request: Request, force: bool = Query(default=False)) -> JSONResponse:
        denied = guard.check(request, guard.sync_limiter)
        if denied is not None:
            return denied
        # Read after the token check (not a declared parameter): a disabled endpoint stays 404.
        try:
            lookback_days = parse_lookback_days(request.query_params.get("lookback_days"))
        except ValueError:
            return _error(
                422, "validation_error",
                f"lookback_days deve essere un intero tra {FORCED_LOOKBACK_MIN_DAYS} e {FORCED_LOOKBACK_MAX_DAYS}",
            )
        if lookback_days is not None:
            # History rebuild (TASK-100): the same run as the admin "rebuild-history".
            started = market_data_sync.start_in_background(REBUILD_TRIGGER, lookback_days=lookback_days)
            if isinstance(started, AlreadyRunning):
                return _already_running(started.run_id)
            logger.info(
                "market_data_sync external rebuild accepted run_id=%s lookback_days=%s", started.run_id, lookback_days,
            )
            return JSONResponse(
                status_code=202,
                content={"run_id": started.run_id, "status": "running", "lookback_days": lookback_days},
            )
        if not force and not market_data_sync.needs_sync():
            overview = market_data_sync.overview()
            finished = (overview.get("last_success") or {}).get("finished_at")
            return JSONResponse(
                status_code=200,
                content={
                    "status": "up_to_date",
                    "last_successful_price_sync": finished.isoformat() if finished is not None else None,
                },
            )
        started = market_data_sync.start_in_background("external")
        if isinstance(started, AlreadyRunning):
            return _already_running(started.run_id)
        logger.info("market_data_sync external trigger accepted run_id=%s force=%s", started.run_id, force)
        return JSONResponse(status_code=202, content={"run_id": started.run_id, "status": "running"})

    @router.get(STATUS_PATH, include_in_schema=False)
    def market_data_sync_status(request: Request) -> JSONResponse:
        denied = guard.check(request, guard.status_limiter)
        if denied is not None:
            return denied
        return JSONResponse(status_code=200, content=jsonable_encoder(market_data_sync.status_payload()))

    if realign_service is not None:
        _register_quote_currency_routes(router, guard, realign_service)

    return guard


def _register_quote_currency_routes(router: APIRouter, guard: InternalSyncGuard, realign_service) -> None:
    """TASK-100: the admin quote currency maintenance behind the sync token (same service, same JSON)."""

    @router.get(QUOTE_CURRENCY_PATH, include_in_schema=False)
    def internal_quote_currency_preview(request: Request) -> JSONResponse:
        denied = guard.check(request, guard.sync_limiter)
        if denied is not None:
            return denied
        plan = realign_service.preview()
        logger.info(
            "internal quote_currency preview provider=%s candidates=%s changes=%s skipped=%s",
            plan.provider, plan.candidates, len(plan.changes), len(plan.skipped),
        )
        return JSONResponse(status_code=200, content=jsonable_encoder(quote_currency_preview_payload(plan)))

    # async: the body is read only after the token check; the service runs in the threadpool.
    @router.post(QUOTE_CURRENCY_APPLY_PATH, include_in_schema=False)
    async def internal_quote_currency_apply(request: Request) -> JSONResponse:
        denied = guard.check(request, guard.sync_limiter)
        if denied is not None:
            return denied
        try:
            payload = AdminQuoteCurrencyApplyRequest.model_validate_json(await request.body())
        except ValidationError as exc:
            fields = sorted({".".join(str(part) for part in err.get("loc", ())) or "body" for err in exc.errors()})
            return _error(
                422, "validation_error",
                "Body non valido: atteso {asset_ids: [interi positivi]}, da 1 a 500 id "
                f"(campi: {', '.join(fields)[:120]})",
            )
        result = await run_in_threadpool(realign_service.apply, payload.asset_ids)
        logger.info(
            "internal quote_currency apply requested=%s applied=%s not_applied=%s fx_failed=%s",
            len(result.requested), len(result.applied), len(result.not_applied), len(result.fx.failed),
        )
        return JSONResponse(status_code=200, content=jsonable_encoder(quote_currency_apply_payload(result)))
