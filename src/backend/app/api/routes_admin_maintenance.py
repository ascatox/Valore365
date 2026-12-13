"""Manutenzione dei dati di mercato dall'area Admin (TASK-41 / TASK-100), solo ``require_admin``.

GET  /api/admin/assets/quote-currency
    Anteprima, nessuna scrittura: {provider, candidates, changes: [{asset_id, symbol,
    provider_symbol, stored, provider, portfolio_count}], skipped: [{asset_id, symbol,
    provider_symbol, reason}]}.
POST /api/admin/assets/quote-currency/apply   body {asset_ids: [int]} (1..500)
    Ricalcola il piano lato server sui soli id ricevuti (le valute del client non
    vengono mai usate), aggiorna assets.quote_currency dove vale ancora il valore
    letto, poi scarica 2000 giorni di storico FX delle coppie delle nuove valute.
    Risposta: modifiche applicate, id non applicati con il motivo, portafogli
    coinvolti, coppie FX richieste/aggiornate/senza dati/fallite.
POST /api/admin/market-data/rebuild-history?days=2000   (days 30..2000)
    Avvia in background la sincronizzazione dei dati di mercato (TASK-54) con la
    finestra forzata di ``days`` giorni per barre e cambi, più le barre dei
    benchmark (trigger 'admin_rebuild'): le chiusure salvate rettificate per i
    dividendi vengono riscritte con le chiusure non rettificate.
    202 {run_id, status: 'running', lookback_days}; 409 {code: 'already_running',
    run_id} se una sincronizzazione è già in corso.
GET  /api/admin/market-data/rebuild-history
    Stato della sincronizzazione (status_payload: ultima run con i passi, run in
    corso, ultima riuscita, asset in ritardo).

Nessun limite di frequenza aggiuntivo (come gli altri endpoint admin): le
operazioni lunghe passano dal lock della sincronizzazione. Le stesse azioni sono
esposte con il token della sincronizzazione in routes_internal.py (workflow
GitHub "Market Data Maintenance"), con le stesse risposte
(quote_currency_preview_payload / quote_currency_apply_payload).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from ..auth import AuthContext, require_admin
from ..models import (
    AdminQuoteCurrencyApplyRequest,
    AdminQuoteCurrencyApplyResult,
    AdminQuoteCurrencyChange,
    AdminQuoteCurrencyPreview,
    AdminQuoteCurrencySkipped,
    ErrorResponse,
)
from ..services.market_data_sync import FORCED_LOOKBACK_MAX_DAYS, FORCED_LOOKBACK_MIN_DAYS, AlreadyRunning

logger = logging.getLogger(__name__)

QUOTE_CURRENCY_PATH = "/admin/assets/quote-currency"
QUOTE_CURRENCY_APPLY_PATH = "/admin/assets/quote-currency/apply"
REBUILD_HISTORY_PATH = "/admin/market-data/rebuild-history"
REBUILD_TRIGGER = "admin_rebuild"

_ADMIN_ERRORS = {403: {"model": ErrorResponse}}


def _change(change) -> AdminQuoteCurrencyChange:
    return AdminQuoteCurrencyChange(
        asset_id=change.asset_id,
        symbol=change.symbol,
        provider_symbol=change.provider_symbol,
        stored=change.stored,
        provider=change.provider,
        portfolio_count=change.portfolios,
    )


# Serializzazione condivisa con gli endpoint interni (routes_internal.py): stesse risposte.


def quote_currency_preview_payload(plan) -> AdminQuoteCurrencyPreview:
    """Risposta dell'anteprima da un RealignmentPlan."""
    return AdminQuoteCurrencyPreview(
        provider=plan.provider,
        candidates=plan.candidates,
        changes=[_change(c) for c in plan.changes],
        skipped=[
            AdminQuoteCurrencySkipped(
                asset_id=s.asset_id, symbol=s.symbol, provider_symbol=s.provider_symbol or None, reason=s.reason,
            )
            for s in plan.skipped
        ],
    )


def quote_currency_apply_payload(result) -> AdminQuoteCurrencyApplyResult:
    """Risposta dell'applicazione da un RealignmentResult."""
    return AdminQuoteCurrencyApplyResult(
        requested=len(result.requested),
        applied=[_change(c) for c in result.applied],
        applied_count=len(result.applied),
        not_applied=result.not_applied,
        portfolios_affected=len(result.portfolio_ids),
        fx_days=result.fx.days,
        fx_pairs_requested=[f"{f}/{t}" for f, t in result.fx.pairs],
        fx_pairs_updated=result.fx.updated,
        fx_pairs_no_data=result.fx.no_data,
        fx_pairs_failed=result.fx.failed,
    )


def register_admin_maintenance_routes(router: APIRouter, *, realign_service, market_data_sync) -> None:
    @router.get(QUOTE_CURRENCY_PATH, response_model=AdminQuoteCurrencyPreview, responses=_ADMIN_ERRORS)
    def preview_quote_currency_realignment(
        _auth: AuthContext = Depends(require_admin),
    ) -> AdminQuoteCurrencyPreview:
        """Asset la cui valuta di quotazione salvata differisce da quella del provider (nessuna scrittura)."""
        plan = realign_service.preview()
        logger.info(
            "admin quote_currency preview provider=%s candidates=%s changes=%s skipped=%s",
            plan.provider, plan.candidates, len(plan.changes), len(plan.skipped),
        )
        return quote_currency_preview_payload(plan)

    @router.post(QUOTE_CURRENCY_APPLY_PATH, response_model=AdminQuoteCurrencyApplyResult, responses=_ADMIN_ERRORS)
    def apply_quote_currency_realignment(
        payload: AdminQuoteCurrencyApplyRequest,
        _auth: AuthContext = Depends(require_admin),
    ) -> AdminQuoteCurrencyApplyResult:
        """Applica il riallineamento agli asset scelti, ricalcolando il piano lato server."""
        return quote_currency_apply_payload(realign_service.apply(payload.asset_ids))

    @router.post(REBUILD_HISTORY_PATH, status_code=202, responses={**_ADMIN_ERRORS, 409: {"model": ErrorResponse}})
    def rebuild_market_data_history(
        days: int = Query(default=FORCED_LOOKBACK_MAX_DAYS, ge=FORCED_LOOKBACK_MIN_DAYS, le=FORCED_LOOKBACK_MAX_DAYS),
        _auth: AuthContext = Depends(require_admin),
    ) -> JSONResponse:
        """Riscarica ``days`` giorni di barre e cambi per tutti gli asset in portafoglio (in background)."""
        started = market_data_sync.start_in_background(REBUILD_TRIGGER, lookback_days=days)
        if isinstance(started, AlreadyRunning):
            return JSONResponse(
                status_code=409,
                content={
                    "code": "already_running",
                    "run_id": started.run_id,
                    "error": {
                        "code": "already_running",
                        "message": "Sincronizzazione dei dati di mercato già in corso",
                        "details": {"run_id": started.run_id},
                    },
                },
            )
        logger.info("admin market data rebuild accepted run_id=%s lookback_days=%s", started.run_id, days)
        return JSONResponse(
            status_code=202, content={"run_id": started.run_id, "status": "running", "lookback_days": days},
        )

    @router.get(REBUILD_HISTORY_PATH, responses=_ADMIN_ERRORS)
    def market_data_rebuild_status(_auth: AuthContext = Depends(require_admin)) -> dict[str, Any]:
        """Ultima run della sincronizzazione (passi compresi), run in corso, ultima riuscita."""
        return jsonable_encoder(market_data_sync.status_payload())
